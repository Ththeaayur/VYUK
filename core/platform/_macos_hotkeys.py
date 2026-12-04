"""macOS global hotkeys via a CGEventTap (Mac Phase 6, Group B, 2026-12-04).

The Mac backend for :class:`core.desktop.hotkeys.HotkeyDaemon`:
the same five VYUK actions as the Windows RegisterHotKey backend,
listened for with a Quartz ``CGEventTap`` (pyobjc, already a
darwin-only dependency — Phase 3) instead of a per-combo OS
registration, because macOS has no RegisterHotKey equivalent.

Why a tap, and why no new dependency: ``CGEventTapCreate`` is the
API every Mac global-hotkey implementation bottoms out in, pyobjc
already ships it, and the tap gives VYUK the two behaviours the
Windows backend relies on — (1) the combo is CONSUMED: the
callback returns NULL for a matched key event, so it never reaches
the foreground app (the plan's section 2b requirement: reproduce
the consume behaviour or say it cannot — the tap reproduces it);
(2) key-UP is visible natively, so push-to-talk release needs no
polling loop (Windows recovers the release by polling
``GetAsyncKeyState`` because RegisterHotKey only reports key-down).
No new dependency was needed, so none was added.

Trust: a session event tap only receives events when the process
is trusted for Accessibility. ``start()`` checks
``AXIsProcessTrusted`` FIRST (the no-prompt preflight — the
prompting WithOptions variant is never called) and refuses with
the exact Settings path (``core.macos_permissions``) when
untrusted; an unprobed trust state refuses too, never proceeds
blind. If tap creation still fails after trust, the refusal
names Input Monitoring — the other grant macOS requires for
keyboard event taps — with its Settings path. Which of the two
grants a real Mac actually demands is UNVERIFIED (D-MAC-6: no
Mac exists); the field check must confirm it.

Conflicts: macOS has no public API to ask "is this combo already
a global hotkey" (unlike RegisterHotKey, which fails). What CAN
be checked is checked, and checked BEFORE anything is
registered: (a) the curated RESERVED_COMBOS table — the macOS
system shortcuts the OS consumes before apps see them (plus
Cmd+Q, the standard shortcut every app relies on); (b) a combo
already registered in this process, under another action.
Either conflict REFUSES with the combo and its owner named,
never silently swallows or overrides. The honest limit, stated
here and in the Phase 6 Group B record: a third-party app's
hotkey for the same combo cannot be detected at registration —
there is no API for it — so VYUK cannot promise exclusivity
against other apps, only that it never knowingly takes a system
combo or one it already owns.

Combos are key-name sets in the daemon's language
(``{"ctrl", "shift", "n"}``); this module translates them to a
modifier mask + macOS keycode (``kVK_ANSI_*`` values from
HIToolbox/Events.h, positional — the physical key, so the combo
is layout-independent the way the Windows VK path is). Mac
keyboards have no Break/Pause key, so the daemon maps panic to
Ctrl+Option+P on Mac; that mapping lives in hotkeys.py, not here.

All pyobjc imports are lazy, inside ``_load_frameworks`` via
``importlib`` — module import succeeds headless on
Linux/Windows with no Mac libraries installed, and a missing
pyobjc is reported as unavailable, never raised at import time.
Tests inject fake frameworks through the ``frameworks``
constructor argument (a namespace with ``Quartz`` /
``CoreFoundation`` / ``ApplicationServices`` attributes); the
real load builds the same shape from the real modules.
"""

from __future__ import annotations

import importlib
import threading
import types

from core.macos_permissions import (
    accessibility_denied_hint,
    input_monitoring_denied_hint,
)

__all__ = [
    "MacHotkeyTap",
    "RESERVED_COMBOS",
    "combo_display",
    "combo_to_tap_spec",
    "normalize_combo",
]

# -- CGEvent constants (CGEventTypes.h / CGEvent.h) -------------------
# Fixed numerics, not read off Quartz: the pure translation and
# matching below must work headless, and these values are stable
# public API. The tap creation itself still goes through Quartz.

_KCG_EVENT_KEY_DOWN = 10
_KCG_EVENT_KEY_UP = 11
_KCG_EVENT_FLAGS_CHANGED = 12
_KCG_EVENT_TAP_DISABLED_BY_TIMEOUT = 0xFFFFFFFE
_KCG_EVENT_TAP_DISABLED_BY_USER_INPUT = 0xFFFFFFFF

_KCG_HID_EVENT_TAP = 0
_KCG_SESSION_EVENT_TAP = 1
_KCG_HEAD_INSERT_EVENT_TAP = 0
_KCG_EVENT_TAP_OPTION_DEFAULT = 0

# CGEventField (CGEventTypes.h): autorepeat 8, keycode 9.
_KCG_KEYBOARD_EVENT_AUTOREPEAT = 8
_KCG_KEYBOARD_EVENT_KEYCODE = 9

# CGEventFlags (CGEventTypes.h): the four modifier bits.
_KCG_FLAG_MASK_SHIFT = 1 << 17
_KCG_FLAG_MASK_CONTROL = 1 << 18
_KCG_FLAG_MASK_ALTERNATE = 1 << 19
_KCG_FLAG_MASK_COMMAND = 1 << 20
_MODIFIER_FLAGS_MASK = (
    _KCG_FLAG_MASK_SHIFT
    | _KCG_FLAG_MASK_CONTROL
    | _KCG_FLAG_MASK_ALTERNATE
    | _KCG_FLAG_MASK_COMMAND
)

# The tap listens for key-down + key-up only. Modifier presses
# arrive as flags on the key event, so no flags-changed mask is
# needed — less traffic, no modifier state to track.
_TAP_EVENT_MASK = (1 << _KCG_EVENT_KEY_DOWN) | (1 << _KCG_EVENT_KEY_UP)

# -- key names -> macOS keycodes (kVK_ANSI_* , HIToolbox/Events.h) ---
# Positional: the physical key, not the character it types on the
# current layout. Letters/digits/punctuation + the named keys the
# reserved table and the daemon's combos need.

_KEYCODE_FOR_KEY = {
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04,
    "g": 0x05, "z": 0x06, "x": 0x07, "c": 0x08, "v": 0x09,
    "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F,
    "y": 0x10, "t": 0x11,
    "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16,
    "5": 0x17, "=": 0x18, "9": 0x19, "7": 0x1A, "-": 0x1B,
    "8": 0x1C, "0": 0x1D, "]": 0x1E, "o": 0x1F, "u": 0x20,
    "[": 0x21, "i": 0x22, "p": 0x23, "return": 0x24, "l": 0x25,
    "j": 0x26, "'": 0x27, "k": 0x28, ";": 0x29, "\\": 0x2A,
    ",": 0x2B, "/": 0x2C, "n": 0x2D, "m": 0x2E, ".": 0x2F,
    "tab": 0x30, "space": 0x31, "`": 0x32, "delete": 0x33,
    "escape": 0x35,
    "f17": 0x40, "f18": 0x4F, "f19": 0x50, "f20": 0x51,
    "f5": 0x60, "f6": 0x61, "f7": 0x62, "f3": 0x63, "f8": 0x64,
    "f9": 0x65, "f11": 0x67, "f13": 0x69, "f16": 0x6A, "f14": 0x6B,
    "f10": 0x6D, "f12": 0x6F, "f15": 0x70,
    "help": 0x72, "home": 0x73, "pageup": 0x74,
    "forwarddelete": 0x75, "f4": 0x76, "end": 0x77, "f2": 0x78,
    "pagedown": 0x79, "f1": 0x7A,
    "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
}

# Modifier name -> CGEventFlags bit.
_FLAG_FOR_MODIFIER = {
    "ctrl": _KCG_FLAG_MASK_CONTROL,
    "shift": _KCG_FLAG_MASK_SHIFT,
    "alt": _KCG_FLAG_MASK_ALTERNATE,
    "cmd": _KCG_FLAG_MASK_COMMAND,
}

# Aliases into the canonical names above.
_KEY_ALIASES = {
    "option": "alt",
    "command": "cmd",
    "esc": "escape",
    "enter": "return",
}

_MODIFIER_DISPLAY = {
    "ctrl": "Ctrl",
    "alt": "Option",
    "shift": "Shift",
    "cmd": "Cmd",
}
# Display order: the daemon's Windows combos read Ctrl-first, and
# macOS convention is Control, Option, Shift, Command — same order.
_MODIFIER_ORDER = ("ctrl", "alt", "shift", "cmd")

_KEY_DISPLAY = {
    "space": "Space",
    "escape": "Escape",
    "return": "Return",
    "tab": "Tab",
    "delete": "Delete",
    "forwarddelete": "Forward Delete",
    "pageup": "Page Up",
    "pagedown": "Page Down",
    "home": "Home",
    "end": "End",
    "help": "Help",
    "up": "Up",
    "down": "Down",
    "left": "Left",
    "right": "Right",
}

# -- reserved combos --------------------------------------------------
# macOS system shortcuts the OS consumes before apps see them,
# plus Cmd+Q: not a system shortcut, but the standard shortcut
# every app relies on — swallowing it globally would break quit
# in every app. A combo in this table is refused, never taken.
# The table is curated, not exhaustive: macOS offers no API to
# enumerate every system or third-party hotkey (see module
# docstring). It can grow; every entry must resolve to a real
# keycode (pinned by the suite).

RESERVED_COMBOS = {
    frozenset({"cmd", "space"}): "Spotlight search",
    frozenset({"cmd", "alt", "space"}): "Spotlight search in a Finder window",
    frozenset({"cmd", "tab"}): "Application Switcher",
    frozenset({"cmd", "alt", "escape"}): "Force Quit",
    frozenset({"cmd", "shift", "3"}): "Screenshot (entire screen)",
    frozenset({"cmd", "shift", "4"}): "Screenshot (selected area)",
    frozenset({"cmd", "shift", "5"}): "Screenshot options",
    frozenset({"ctrl", "up"}): "Mission Control",
    frozenset({"ctrl", "down"}): "Mission Control (application windows)",
    frozenset({"ctrl", "left"}): "Move left a Space",
    frozenset({"ctrl", "right"}): "Move right a Space",
    frozenset({"ctrl", "space"}): "Previous input source",
    frozenset({"cmd", "q"}): "Quit application (the standard shortcut every app relies on)",
}


def normalize_combo(keys):
    """A combo spec -> frozenset of canonical key names, or None.

    Accepts a set/frozenset/list/tuple of names, or a "+"-joined
    string ("Ctrl+Shift+N"). Names are lower-cased; " " becomes
    "space"; "option"/"command"/"esc"/"enter" become their
    canonical names. Empty input -> None."""
    if isinstance(keys, str):
        parts = keys.split("+")
    else:
        try:
            parts = list(keys)
        except TypeError:  # noqa: BLE001 — an un-iterable spec is empty
            return None
    out = set()
    for part in parts:
        name = str(part)
        if name.strip() == "":
            # A whitespace-only part names the space key (the
            # daemon's _handle_press maps " " -> "space" the same
            # way); an empty part names nothing.
            if name:
                out.add("space")
            continue
        name = name.strip().lower()
        name = _KEY_ALIASES.get(name, name)
        out.add(name)
    return frozenset(out) if out else None


def combo_display(combo):
    """The human form of a combo: "Ctrl+Shift+N", "Ctrl+Option+P"."""
    combo = normalize_combo(combo) or frozenset()
    parts = [_MODIFIER_DISPLAY[m] for m in _MODIFIER_ORDER if m in combo]
    for key in sorted(k for k in combo if k not in _FLAG_FOR_MODIFIER):
        if key in _KEY_DISPLAY:
            parts.append(_KEY_DISPLAY[key])
        elif len(key) == 1:
            parts.append(key.upper())
        elif key.startswith("f") and key[1:].isdigit():
            parts.append(key.upper())
        else:
            parts.append(key.capitalize())
    return "+".join(parts) if parts else "(empty combo)"


def combo_to_tap_spec(combo):
    """(modifier mask, keycode) for a combo, or (None, reason).

    A global hotkey must hold at least one modifier and name
    exactly one non-modifier key: a bare key would swallow a
    plain keystroke in every app, and two keys is not a combo.
    The reason names the problem, never just "invalid"."""
    combo = normalize_combo(combo) or frozenset()
    modifiers = frozenset(k for k in combo if k in _FLAG_FOR_MODIFIER)
    keys = [k for k in combo if k not in _FLAG_FOR_MODIFIER]
    display = combo_display(combo)
    if not modifiers:
        return None, (f"{display} has no modifier — a global hotkey "
                      "must hold at least one modifier, or it would "
                      "swallow a plain key in every app")
    if not keys:
        return None, f"{display} has modifiers but no key"
    if len(keys) > 1:
        return None, (f"{display} names more than one key "
                      f"({', '.join(sorted(keys))}) — one combo fires "
                      "one key")
    key = keys[0]
    keycode = _KEYCODE_FOR_KEY.get(key)
    if keycode is None:
        return None, (f"{display} names an unknown key {key!r} — "
                      "there is no macOS keycode for it")
    mask = 0
    for mod in modifiers:
        mask |= _FLAG_FOR_MODIFIER[mod]
    return (mask, keycode), ""


class MacHotkeyTap:
    """One CGEventTap owning a set of global hotkey combos.

    ``on_press(action)`` / ``on_release(action)`` fire on the tap
    thread — the daemon's dispatch (which guards its callbacks)
    is the intended sink. Registration is pure validation and
    works before or after ``start()``; a late registration takes
    effect live, because the callback reads the registry on every
    event. ``start()`` only creates the tap; ``stop()`` tears it
    down. Neither ever raises for a refused combo or a missing
    grant — the (ok, reason) return carries the verdict.
    """

    def __init__(self, on_press=None, on_release=None, frameworks=None):
        self.on_press = on_press
        self.on_release = on_release
        self._frameworks = frameworks
        self._frameworks_cache = None
        self._registered = {}  # action -> (combo, modifier mask, keycode)
        self._lock = threading.Lock()
        self._running = False
        self._tap = None
        self._source = None
        self._run_loop = None
        self._thread = None
        self._ready = None
        self._outcome = {}
        # The bound callback, kept alive while the tap holds it.
        self._tap_callback = None

    # -- framework loading (lazy pyobjc, injected fakes for tests) ----

    def _load_frameworks(self):
        """(frameworks, reason). Mirrors MacNative._load_frameworks:
        an injected namespace is used as-is when it carries a
        ``Quartz`` attribute; a missing pyobjc reports unavailable
        with a reason and never raises."""
        if self._frameworks is not None:
            if getattr(self._frameworks, "Quartz", None) is not None:
                return self._frameworks, ""
            return None, ("the injected native frameworks carry no "
                          "Quartz module, so no macOS hotkey tap can run")
        if self._frameworks_cache is not None:
            return self._frameworks_cache
        try:
            quartz = importlib.import_module("Quartz")
        except Exception as exc:  # noqa: BLE001 — absence is a verdict
            result = (None, f"pyobjc (Quartz) is not installed "
                            f"({type(exc).__name__}: {exc})")
            self._frameworks_cache = result
            return result
        try:
            core_foundation = importlib.import_module("CoreFoundation")
        except Exception as exc:  # noqa: BLE001 — the run loop needs it
            result = (None, f"pyobjc (CoreFoundation) is not installed "
                            f"({type(exc).__name__}: {exc})")
            self._frameworks_cache = result
            return result
        try:
            app_services = importlib.import_module("ApplicationServices")
        except Exception:  # noqa: BLE001 — trust is then unverifiable
            app_services = None
        result = (types.SimpleNamespace(
            Quartz=quartz, CoreFoundation=core_foundation,
            ApplicationServices=app_services), "")
        self._frameworks_cache = result
        return result

    def _ax_trusted(self, frameworks):
        """True when AXIsProcessTrusted reports the Accessibility
        grant, False when it reports untrusted, None when the
        probe is unavailable (unknown — start() refuses on
        unknown, never proceeds blind). Mirrors
        MacNative._ax_trusted."""
        services = getattr(frameworks, "ApplicationServices", None)
        if services is None:
            return None
        probe = getattr(services, "AXIsProcessTrusted", None)
        if probe is None:
            return None
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 — an unreadable probe is unknown
            return None

    # -- registration ---------------------------------------------------

    def register(self, action, keys):
        """Register `keys` for `action`. (True, "") on success;
        (False, reason) on refusal — the reason names the combo
        and what owns it. A system combo, a combo another action
        already owns, and a malformed combo all refuse; nothing
        is ever silently swallowed or overridden. Re-registering
        the same action with the same combo is a no-op success."""
        if not isinstance(action, str) or not action:
            return False, "refused — a hotkey action needs a name"
        combo = normalize_combo(keys)
        if combo is None:
            return False, "refused — the hotkey combo is empty"
        spec, error = combo_to_tap_spec(combo)
        if spec is None:
            return False, f"refused — {error}"
        display = combo_display(combo)
        owner = RESERVED_COMBOS.get(combo)
        if owner is not None:
            return False, (f"refused — {display} is a macOS system "
                           f"shortcut ({owner}); VYUK will not override it")
        with self._lock:
            for other_action, (other_combo, _m, _k) in self._registered.items():
                if other_action != action and other_combo == combo:
                    return False, (f"refused — {display} is already "
                                   f"registered for '{other_action}'; VYUK "
                                   "will not register one combo twice")
            existing = self._registered.get(action)
            if existing is not None and existing[0] == combo:
                return True, "already registered"
            self._registered[action] = (combo, spec[0], spec[1])
        return True, ""

    def unregister(self, action):
        """Remove `action`'s combo. (True, "") on success;
        (False, reason) when nothing is registered for it."""
        with self._lock:
            if action not in self._registered:
                return False, (f"refused — no hotkey is registered for "
                               f"'{action}'")
            del self._registered[action]
        return True, ""

    def registered_combos(self):
        """{action: display} for every registered combo."""
        with self._lock:
            return {action: combo_display(combo)
                    for action, (combo, _m, _k)
                    in self._registered.items()}

    @property
    def is_running(self):
        return self._running and self._thread is not None

    # -- lifecycle ------------------------------------------------------

    def start(self):
        """Create the event tap and run it on a daemon thread.

        (True, "") when the tap is live; (False, reason) when the
        frameworks are absent, Accessibility trust is denied or
        unverifiable, or tap creation fails. The trust check runs
        BEFORE any tap is created, so an untrusted process never
        owns a half-live tap."""
        if self._running:
            return False, "already running — the Mac hotkey tap is live"
        frameworks, reason = self._load_frameworks()
        if frameworks is None:
            return False, f"macOS hotkeys unavailable — {reason}"
        trusted = self._ax_trusted(frameworks)
        if trusted is False:
            hint = accessibility_denied_hint("darwin")
            return False, (hint or "macOS has Accessibility off for "
                           "VYUK, so global hotkeys cannot be delivered.")
        if trusted is None:
            return False, ("macOS hotkeys unavailable — Accessibility "
                           "trust could not be verified "
                           "(AXIsProcessTrusted is unreachable), so VYUK "
                           "will not pretend the hotkeys are live")
        self._running = True
        self._ready = threading.Event()
        self._outcome = {}
        # Keep the bound method alive while the tap holds it.
        self._tap_callback = self._callback
        thread = threading.Thread(target=self._run, daemon=True,
                                  name="MacHotkeyTap")
        self._thread = thread
        thread.start()
        if not self._ready.wait(timeout=2.0):
            self._running = False
            self._thread = None
            return False, ("macOS hotkeys unavailable — the event-tap "
                           "thread did not start in time")
        if not self._outcome.get("ok"):
            self._running = False
            self._thread = None
            return False, self._outcome.get(
                "error", "macOS hotkeys unavailable — the event tap "
                         "could not be created")
        return True, ""

    def _run(self):
        """Tap-thread body: create the tap, hang it on this
        thread's run loop, enable it, run the loop until stop().
        Mirrors the Win32 backend's ready/outcome handshake."""
        frameworks, _reason = self._load_frameworks()
        quartz = frameworks.Quartz
        core_foundation = frameworks.CoreFoundation
        try:
            tap = quartz.CGEventTapCreate(
                _KCG_SESSION_EVENT_TAP, _KCG_HEAD_INSERT_EVENT_TAP,
                _KCG_EVENT_TAP_OPTION_DEFAULT, _TAP_EVENT_MASK,
                self._tap_callback, None)
        except Exception as exc:  # noqa: BLE001 — reported to start()
            self._outcome["error"] = (
                "CGEventTapCreate raised "
                f"({type(exc).__name__}: {exc})")
            self._ready.set()
            return
        if tap is None:
            hint = input_monitoring_denied_hint("darwin")
            self._outcome["error"] = (
                "CGEventTapCreate returned NULL — macOS refused the "
                "event tap. Accessibility is trusted, so the remaining "
                "grant is Input Monitoring: "
                + (hint or "turn on Input Monitoring for VYUK."))
            self._ready.set()
            return
        self._tap = tap
        try:
            source = core_foundation.CFMachPortCreateRunLoopSource(
                None, tap, 0)
            self._source = source
            run_loop = core_foundation.CFRunLoopGetCurrent()
            self._run_loop = run_loop
            core_foundation.CFRunLoopAddSource(
                run_loop, source,
                core_foundation.kCFRunLoopCommonModes)
            quartz.CGEventTapEnable(tap, True)
        except Exception as exc:  # noqa: BLE001 — reported to start()
            self._outcome["error"] = (
                "the event tap could not be put on a run loop "
                f"({type(exc).__name__}: {exc})")
            self._ready.set()
            return
        self._outcome["ok"] = True
        self._ready.set()
        try:
            core_foundation.CFRunLoopRun()
        except Exception:  # noqa: BLE001 — the loop ending is the stop
            pass

    def stop(self):
        """Stop the tap and its run loop. Never raises; safe to
        call twice or before start()."""
        self._running = False
        tap = self._tap
        if tap is not None:
            try:
                frameworks, _reason = self._load_frameworks()
                if frameworks is not None:
                    try:
                        frameworks.Quartz.CGEventTapEnable(tap, False)
                    except Exception:  # noqa: BLE001 — teardown is best-effort
                        pass
                    try:
                        if self._run_loop is not None:
                            frameworks.CoreFoundation.CFRunLoopStop(
                                self._run_loop)
                    except Exception:  # noqa: BLE001 — teardown is best-effort
                        pass
            except Exception:  # noqa: BLE001 — teardown is best-effort
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)
        if tap is not None:
            try:
                frameworks, _reason = self._load_frameworks()
                if frameworks is not None:
                    frameworks.CoreFoundation.CFMachPortInvalidate(tap)
            except Exception:  # noqa: BLE001 — teardown is best-effort
                pass
        self._tap = None
        self._source = None
        self._run_loop = None
        self._thread = None

    # -- the tap callback -------------------------------------------------

    def _callback(self, proxy, event_type, event, refcon):
        """The CGEventTap callback. Returns the event to pass it
        on, or None to swallow it (the combo is consumed). Never
        raises: a failing callback passes the event through
        rather than killing the tap thread."""
        try:
            return self._callback_inner(proxy, event_type, event, refcon)
        except Exception:  # noqa: BLE001 — pass through, never die
            return event

    def _callback_inner(self, proxy, event_type, event, refcon):
        if event_type == _KCG_EVENT_TAP_DISABLED_BY_TIMEOUT:
            # macOS disabled the tap because a callback ran long;
            # re-enable it. (The user-disabled pseudo-event is NOT
            # re-enabled: the user disabled it on purpose.)
            try:
                frameworks, _reason = self._load_frameworks()
                if frameworks is not None and self._tap is not None:
                    frameworks.Quartz.CGEventTapEnable(self._tap, True)
            except Exception:  # noqa: BLE001 — a failed re-enable is silent
                pass
            return event
        if event_type not in (_KCG_EVENT_KEY_DOWN, _KCG_EVENT_KEY_UP):
            return event
        frameworks, _reason = self._load_frameworks()
        if frameworks is None:
            return event
        quartz = frameworks.Quartz
        try:
            keycode = int(quartz.CGEventGetIntegerValueField(
                event, _KCG_KEYBOARD_EVENT_KEYCODE))
            flags = int(quartz.CGEventGetFlags(event))
            autorepeat = int(quartz.CGEventGetIntegerValueField(
                event, _KCG_KEYBOARD_EVENT_AUTOREPEAT))
        except Exception:  # noqa: BLE001 — an unreadable event passes through
            return event
        if autorepeat:
            # Repeats are not edges; the first press already fired.
            return event
        action = self._match(flags, keycode)
        if action is None:
            return event
        if event_type == _KCG_EVENT_KEY_DOWN:
            if self.on_press is not None:
                try:
                    self.on_press(action)
                except Exception:  # noqa: BLE001 — a broken action never kills the tap
                    pass
        else:
            if self.on_release is not None:
                try:
                    self.on_release(action)
                except Exception:  # noqa: BLE001 — a broken action never kills the tap
                    pass
        # Swallow: the combo is consumed, never typed into the app.
        return None

    def _match(self, flags, keycode):
        """The action whose combo matches (flags, keycode), or
        None. Modifier matching is exact — extra modifiers mean
        no match, the way RegisterHotKey's mask works — except
        CapsLock / numeric-pad / fn, which are masked out before
        the comparison, so they never break a combo."""
        modifiers = flags & _MODIFIER_FLAGS_MASK
        with self._lock:
            registered = list(self._registered.items())
        for action, (_combo, mask, kc) in registered:
            if kc == keycode and mask == modifiers:
                return action
        return None
