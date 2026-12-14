"""Teach-it-once, live capture — Build Phase 6 (build plan §3).

The three prerequisites named in ``core/w8_wiring_gates.py:22``
(``TEACH_LIVE_CAPTURE_GATE``), built here:

(a) a Windows input + window-event observer
    (:class:`WindowsInputObserver`) — low-level keyboard/mouse
    hooks plus foreground-window polling, via stdlib ``ctypes``
    only. No new dependency: the removed third-party input
    library is not declared and is absent from the frozen
    build, so the observer does not use it. The observer runs ONLY inside an
    explicit teach session started by the user — never at launch,
    never in the background — and stops cleanly when the session
    ends. Off Windows it refuses honestly and no session starts.
(b) an event-to-funnel-tool mapper (:func:`map_event_to_step`) —
    observed events become steps naming EXISTING funnel tools
    (``uia_click_control``, ``uia_type_text`` / ``type_text``,
    ``press_hotkey``, ``launch_application``, ``window_control``),
    replayed through the existing routine path
    (``save_routine`` / ``run_routine`` via ``tools.execute()``).
    There is no parallel execution path. Ambiguous events (a
    click with no identifiable control, an unmapped key) halt
    teaching with the step named — never guessed.
(c) field validation (:func:`validate_taught_steps`) — before a
    taught routine is saved, every mapped step's fields are
    checked (target identifiable, text non-empty and not
    credential-shaped, app name well-formed) and a failure
    refuses the save with the exact step + reason named.

Privacy / safety (plan §0 hard rules):

* Observed input stays on the machine, in memory only, and is
  never uploaded, logged, or stored beyond the taught routine's
  own steps. The raw keystroke buffer is discarded whenever a
  session ends in refusal or halt.
* Passwords/credentials are never recorded. Keystrokes into a
  password field end the session with an honest refusal (the
  check is ``core/input_guard.typing_blocked_reason`` — the same
  guard typing uses, fail-closed on UNKNOWN), and credential-
  shaped typed text is refused the same way. No credential text
  is ever stored — ever.
* A taught routine does NOT auto-confirm: replay runs through
  the existing routine path and its confirm gates, exactly as a
  spelled-out routine does.

What this module does NOT build: a new registry tool (the
typed entry is the ``gui/window_session_typed.py`` hook,
following the Phase 1/2/4/5 pattern); a second routine store
(saved routines reuse ``planner_routines.save_routine`` and its
``data/routines.json`` schema); any change to the confirm gate;
any capture outside the explicit teach session.

UNVERIFIED on Windows: the observer, real UIA targets, and real
replay cannot be proven on Linux. The Windows field check must
prove: perform a 3-step task once on screen, replay by voice
performs the same 3 steps, verified per step, halting on
failure; teach in a password field is refused and nothing is
stored.
"""

from __future__ import annotations

import re
import sys
import threading
import time
from dataclasses import dataclass, field

__all__ = [
    "ObservedEvent",
    "TeachSession",
    "WindowsInputObserver",
    "MacInputObserver",
    "map_event_to_step",
    "validate_taught_steps",
    "matches_teach_command",
    "start_teach_session",
    "stop_teach_session",
    "cancel_teach_session",
    "teach_session_active",
    "replay_taught_routine",
    "OBSERVER_UNAVAILABLE_TEXT",
    "PASSWORD_TEACH_REFUSAL",
    "CREDENTIAL_TEACH_REFUSAL",
]

# ---------------------------------------------------------------------------
# Honest lines
# ---------------------------------------------------------------------------

OBSERVER_UNAVAILABLE_TEXT = (
    "Live teaching needs Windows or a Mac — the input observer "
    "only runs there, and this system is neither, so no teach "
    "session started. Spell out the steps instead with "
    "teach_record_sequence, or teach on a Windows PC or a Mac."
)

PASSWORD_TEACH_REFUSAL = (
    "Stopped teaching: the field you typed or clicked into looks "
    "like a password field, so I won't record it. Passwords are "
    "yours to type — nothing from this session was saved."
)

CREDENTIAL_TEACH_REFUSAL = (
    "Stopped teaching: what you typed looks like a credential "
    "(a password, key, or secret), so I won't record it. Nothing "
    "from this session was saved."
)

_AMBIGUOUS_CLICK = (
    "a click at ({x}, {y}) in {window} had no identifiable "
    "control — I can't tell what you clicked, so I stopped "
    "teaching instead of guessing. Name the control and teach "
    "that step by spelling it out."
)

_AMBIGUOUS_KEY = (
    "an unmapped key ({keys}) has no funnel-tool equivalent — "
    "I stopped teaching instead of guessing what it should do."
)

# Keys the mapper knows how to replay as press_hotkey. Single
# keys plus modifier combos (ctrl/alt/shift/win + one key).
_SINGLE_KEYS = frozenset({
    "enter", "tab", "escape", "esc", "space", "backspace",
    "delete", "up", "down", "left", "right", "home", "end",
    "pageup", "pagedown", "insert",
} | {f"f{n}" for n in range(1, 13)})
_MODIFIERS = frozenset({"ctrl", "alt", "shift", "win"})
_HOTKEY_RE = re.compile(r"^(?:(?:ctrl|alt|shift|win)\+)*[a-z0-9]+$")

# Characters the launch handler refuses (mirrors the shell
# metachar check in the launch_application handler): an app name
# carrying any of these is not a plain app name.
_SHELL_METACHARS = frozenset("; & | < > ` $ ( ) \" ' \\ /")

# Tools the mapper may emit. Anything else is never produced
# here, so a taught routine can only replay through these.
_MAPPABLE_TOOLS = frozenset({
    "uia_click_control", "uia_type_text", "type_text",
    "press_hotkey", "launch_application", "window_control",
})


# ---------------------------------------------------------------------------
# Observed events
# ---------------------------------------------------------------------------

@dataclass
class ObservedEvent:
    """One user action observed inside an explicit teach session.

    ``kind`` is one of: "char" (one printable character typed),
    "hotkey" (a special key or modifier combo, ``keys`` set),
    "click" (mouse click at ``x``/``y``), "launch" (a new app
    came to the foreground, ``app_name`` set), "focus" (the
    foreground window changed, ``window_title`` set).
    ``control_name`` / ``control_type`` come from UIA at the
    moment of the event where the observer could read them; they
    are None when the control could not be identified — which is
    exactly what makes a click ambiguous. ``is_password_field``
    is True when the observer already knows the target is a
    password field; None means unknown (the session re-checks
    with the input guard before recording a type step).
    """

    kind: str
    ts: float = field(default_factory=time.monotonic)
    window_title: str = ""
    control_name: str | None = None
    control_type: str | None = None
    text: str = ""
    keys: str = ""
    app_name: str = ""
    x: int | None = None
    y: int | None = None
    is_password_field: bool | None = None
    source: str = "injected"


# ---------------------------------------------------------------------------
# (b) Event -> funnel-tool mapper
# ---------------------------------------------------------------------------

def _window_arg(window_title):
    """window_title arg for UIA tools: "" means foreground."""
    return (window_title or "").strip()


def map_event_to_step(event):
    """Map one observed event to a taught step, or halt.

    Returns ``(step, halt_reason)`` where ``step`` is a
    ``{"tool": ..., "args": {...}, "verify": {"kind": "ok"}}``
    dict (or None for events that carry no step, e.g. focus
    changes that only set context) and ``halt_reason`` is a
    plain-words reason teaching must stop (or None). Ambiguous
    events halt — they are never mapped to a guessed step.
    """
    if not isinstance(event, ObservedEvent):
        return None, "an observed event was not an event I recognise — teaching stopped"
    kind = (event.kind or "").strip().lower()
    if kind == "focus":
        # A foreground-window change IS a replayable step: the
        # routine must focus the same window before acting in
        # it. Title only — no coordinates, nothing guessed.
        title = (event.window_title or "").strip()
        if not title:
            return None, None
        return {
            "tool": "window_control",
            "args": {"action": "focus", "title_substring": title},
            "verify": {"kind": "ok"},
        }, None
    if kind == "click":
        if event.is_password_field:
            return None, PASSWORD_TEACH_REFUSAL
        name = (event.control_name or "").strip()
        if not name:
            window = event.window_title or "the foreground window"
            return None, _AMBIGUOUS_CLICK.format(
                x=event.x, y=event.y, window=window)
        return {
            "tool": "uia_click_control",
            "args": {"name": name,
                     "window_title": _window_arg(event.window_title)},
            "verify": {"kind": "ok"},
        }, None
    if kind == "type":
        # "type" events arrive pre-flushed by TeachSession (a run
        # of typed characters); a bare type event with no text
        # carries no step.
        text = event.text or ""
        if not text:
            return None, None
        if event.is_password_field:
            return None, PASSWORD_TEACH_REFUSAL
        name = (event.control_name or "").strip()
        if name:
            return {
                "tool": "uia_type_text",
                "args": {"name": name, "text": text,
                         "window_title": _window_arg(event.window_title)},
                "verify": {"kind": "ok"},
            }, None
        return {
            "tool": "type_text",
            "args": {"text": text},
            "verify": {"kind": "ok"},
        }, None
    if kind == "hotkey":
        keys = (event.keys or "").strip().lower()
        if not keys or not _is_known_hotkey(keys):
            return None, _AMBIGUOUS_KEY.format(keys=keys or "(no key)")
        return {
            "tool": "press_hotkey",
            "args": {"keys": keys},
            "verify": {"kind": "ok"},
        }, None
    if kind == "launch":
        app = (event.app_name or "").strip()
        if not app:
            return None, (
                "a new app came to the foreground but I couldn't "
                "tell which app it was — teaching stopped instead "
                "of guessing.")
        return {
            "tool": "launch_application",
            "args": {"app_name": app},
            "verify": {"kind": "ok"},
        }, None
    return None, (
        f"an observed event of kind {kind!r} has no funnel-tool "
        "equivalent — teaching stopped instead of guessing.")


def _is_known_hotkey(keys):
    """True when ``keys`` is a single known key or a modifier
    combo over a known key / single character."""
    if keys in _SINGLE_KEYS:
        return True
    if not _HOTKEY_RE.match(keys):
        return False
    parts = keys.split("+")
    if len(parts) < 2:
        # A bare single character (a-z, 0-9) is a pressable key.
        return len(parts[0]) == 1
    if any(p not in _MODIFIERS for p in parts[:-1]):
        return False
    last = parts[-1]
    return last in _SINGLE_KEYS or len(last) == 1


# ---------------------------------------------------------------------------
# (c) Field validation (before save)
# ---------------------------------------------------------------------------

def _looks_like_credential_text(text):
    """True when typed text is credential-shaped. Uses the
    memory store's ``looks_like_credential`` when importable
    (the same heuristic that refuses credential facts); falls
    back to a keyword check so validation never passes a
    credential merely because an import failed."""
    try:
        from .memory.memory import looks_like_credential
        return bool(looks_like_credential("typed text", text))
    except Exception:  # noqa: BLE001 — fallback below
        pass
    return bool(re.search(
        r"password|passphrase|api[-_ ]?key|secret|access[-_ ]?token",
        str(text or ""), re.IGNORECASE))


def _known_tool_names():
    """Tool names from the live registry, or None when the
    registry cannot be read (validation then falls back to the
    mapper's own tool set — a closed list, never an open one)."""
    try:
        from .funnel.tools_registry import tools as registry
        return {d["name"] for d in registry.get_declarations()}
    except Exception:  # noqa: BLE001 — fallback below
        return None


def validate_taught_steps(steps, known_tools=None):
    """Validate mapped steps before a taught routine is saved.

    Returns a list of ``"step N (<tool>): <reason>"`` strings —
    empty means every step is saveable. Checks: the tool exists
    (live registry when readable, else the mapper's closed set);
    click/type targets are named; typed text is non-empty and
    not credential-shaped; app names are plain names (no shell
    metacharacters, no path separators); hotkeys are known;
    window-control actions are focus/minimize/maximize/close.
    """
    problems = []
    if known_tools is None:
        known_tools = _known_tool_names()
    allowed = set(known_tools) if known_tools is not None else set(_MAPPABLE_TOOLS)
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            problems.append(f"step {index}: is not a step record")
            continue
        tool = step.get("tool", "")
        args = step.get("args") or {}
        if not isinstance(args, dict):
            problems.append(f"step {index} ({tool}): its arguments are not an object")
            continue
        if tool not in allowed:
            problems.append(
                f"step {index} ({tool}): {tool!r} is not a "
                "registered tool, so the routine could not replay it")
            continue
        if tool == "uia_click_control":
            if not str(args.get("name") or "").strip():
                problems.append(
                    f"step {index} ({tool}): no control name — "
                    "a click with no identifiable control cannot be replayed")
        elif tool in ("uia_type_text", "type_text"):
            text = args.get("text")
            if not isinstance(text, str) or not text.strip():
                problems.append(
                    f"step {index} ({tool}): no text to type — "
                    "an empty type step cannot be replayed")
            elif _looks_like_credential_text(text):
                problems.append(
                    f"step {index} ({tool}): the typed text looks "
                    "like a credential, so it can never be saved")
            if tool == "uia_type_text" and not str(args.get("name") or "").strip():
                problems.append(
                    f"step {index} ({tool}): no field name — "
                    "typed text with no identifiable field cannot be replayed")
        elif tool == "press_hotkey":
            keys = str(args.get("keys") or "").strip().lower()
            if not keys or not _is_known_hotkey(keys):
                problems.append(
                    f"step {index} ({tool}): hotkey {keys!r} is "
                    "not a known key, so the routine could not replay it")
        elif tool == "launch_application":
            app = str(args.get("app_name") or "").strip()
            if not app:
                problems.append(
                    f"step {index} ({tool}): no app name — "
                    "an app launch with no name cannot be replayed")
            elif any(ch in _SHELL_METACHARS for ch in app):
                problems.append(
                    f"step {index} ({tool}): app name {app!r} "
                    "contains characters that are not valid in an "
                    "application name")
        elif tool == "window_control":
            action = str(args.get("action") or "").strip().lower()
            if action not in ("focus", "minimize", "maximize", "close"):
                problems.append(
                    f"step {index} ({tool}): window action "
                    f"{action!r} is not one I can replay "
                    "(focus/minimize/maximize/close)")
            if not str(args.get("title_substring") or "").strip():
                problems.append(
                    f"step {index} ({tool}): no window title — "
                    "a window step with no window cannot be replayed")
    return problems


# ---------------------------------------------------------------------------
# (a) Windows input + window-event observer
# ---------------------------------------------------------------------------

def _default_password_probe():
    """The input guard's typing verdict: None means proceed, a
    string is the honest refusal. Fail-closed, as typing is."""
    try:
        from . import input_guard
        return input_guard.typing_blocked_reason()
    except Exception:  # noqa: BLE001 — guard down: refuse, never proceed blind
        return (
            "Refused: the password guard is unavailable, so I "
            "can't verify the focused field isn't a password field."
        )


class WindowsInputObserver:
    """Low-level Windows input + window-event observer.

    Installs ``WH_KEYBOARD_LL`` / ``WH_MOUSE_LL`` hooks and polls
    the foreground window, feeding :class:`ObservedEvent`s to a
    callback. stdlib ``ctypes`` only; all Windows imports happen
    inside :meth:`start`, so importing this module on Linux is
    clean and ``start`` there refuses honestly. Nothing is
    observed before :meth:`start` or after :meth:`stop`.
    """

    def __init__(self, on_event, control_resolver=None):
        self._on_event = on_event
        # control_resolver(x, y, window_title) -> (name, type, is_password)
        # or None. Default resolves via UIA lazily on Windows.
        self._control_resolver = control_resolver
        self._thread = None
        self._stop_event = threading.Event()
        self._running = False
        self._hooks = []
        self._callbacks = []  # keep ctypes callbacks alive
        self._last_window = None
        self._last_exe = None

    @property
    def running(self):
        return self._running

    def start(self):
        """Install the hooks. Returns "" on success, else the
        honest reason nothing was installed."""
        if self._running:
            return ""
        if not sys.platform.startswith("win"):
            return OBSERVER_UNAVAILABLE_TEXT
        try:
            self._install_hooks()
        except Exception as exc:  # noqa: BLE001 — hook install failed
            return (
                "Live teaching couldn't start: the Windows input "
                f"observer failed to install ({exc}). Nothing is "
                "being watched — spell the steps out instead."
            )
        self._running = True
        return ""

    def stop(self):
        """Remove the hooks and stop the pump thread. Always
        leaves nothing hooked, even if start partially failed."""
        self._stop_event.set()
        self._running = False
        # M1 (Mac catch-up): hooks only ever exist on Windows
        # (start() refuses off Windows), so the windll teardown
        # below is Windows-only by construction — guard it
        # explicitly rather than relying on the AttributeError.
        if sys.platform.startswith("win"):
            try:
                import ctypes
                user32 = ctypes.windll.user32
                for hook in self._hooks:
                    try:
                        user32.UnhookWindowsHookEx(hook)
                    except Exception:  # noqa: BLE001 — teardown never raises
                        pass
            except Exception:  # noqa: BLE001 — same rule
                pass
        self._hooks = []
        thread = self._thread
        if thread is not None:
            # M1: the WM_QUIT poke is Windows-only; the join is
            # not — a thread must always be reaped, whatever
            # platform it was started on.
            if sys.platform.startswith("win"):
                try:
                    import ctypes
                    ctypes.windll.user32.PostThreadMessageW(
                        thread.ident, 0x0012, 0, 0)  # WM_QUIT
                except Exception:  # noqa: BLE001 — join still bounds it
                    pass
            thread.join(timeout=5)
        self._thread = None
        self._stop_event.clear()

    # -- hook installation (Windows only; called from start) --
    def _install_hooks(self):
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32

        WH_KEYBOARD_LL = 13
        WH_MOUSE_LL = 14
        WM_KEYDOWN = 0x0100
        WM_SYSKEYDOWN = 0x0104
        WM_LBUTTONDOWN = 0x0201

        class KBDLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("vkCode", wintypes.DWORD),
                        ("scanCode", wintypes.DWORD),
                        ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_void_p)]

        class MSLLHOOKSTRUCT(ctypes.Structure):
            _fields_ = [("pt", wintypes.POINT),
                        ("mouseData", wintypes.DWORD),
                        ("flags", wintypes.DWORD),
                        ("time", wintypes.DWORD),
                        ("dwExtraInfo", ctypes.c_void_p)]

        HOOKPROC = ctypes.WINFUNCTYPE(
            ctypes.c_long, ctypes.c_int, wintypes.WPARAM,
            wintypes.LPARAM)

        observer = self

        def _window_title():
            try:
                hwnd = user32.GetForegroundWindow()
                length = user32.GetWindowTextLengthW(hwnd)
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                return buf.value or ""
            except Exception:  # noqa: BLE001
                return ""

        def _modifiers_down():
            state = []
            for vk, name in ((0x11, "ctrl"), (0x12, "alt"),
                             (0x10, "shift"), (0x5B, "win"),
                             (0x5C, "win")):
                try:
                    if user32.GetAsyncKeyState(vk) & 0x8000:
                        if name not in state:
                            state.append(name)
                except Exception:  # noqa: BLE001
                    pass
            return state

        _VK_NAMES = {
            0x0D: "enter", 0x09: "tab", 0x1B: "escape", 0x20: "space",
            0x08: "backspace", 0x2E: "delete", 0x26: "up",
            0x28: "down", 0x25: "left", 0x27: "right",
            0x24: "home", 0x23: "end", 0x21: "pageup",
            0x22: "pagedown", 0x2D: "insert",
        }
        for _n in range(1, 13):
            _VK_NAMES[0x70 + _n - 1] = f"f{_n}"

        def _emit(event):
            try:
                observer._on_event(event)
            except Exception:  # noqa: BLE001 — observer never breaks input
                pass

        def _keyboard_proc(n_code, w_param, l_param):
            if n_code >= 0 and w_param in (WM_KEYDOWN, WM_SYSKEYDOWN):
                kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = kb.vkCode
                mods = _modifiers_down()
                title = _window_title()
                if mods or vk in _VK_NAMES:
                    key = _VK_NAMES.get(vk)
                    if key is None:
                        # A modified character key (ctrl+c): the
                        # character comes from the virtual key.
                        try:
                            key = chr(vk).lower()
                        except Exception:  # noqa: BLE001
                            key = ""
                    if key:
                        keys = "+".join(mods + [key]) if mods else key
                        _emit(ObservedEvent(
                            kind="hotkey", keys=keys,
                            window_title=title, source="keyboard"))
                    else:
                        _emit(ObservedEvent(
                            kind="hotkey", keys=f"vk-{vk}",
                            window_title=title, source="keyboard"))
                else:
                    # Plain printable character: resolve through
                    # the current layout, else fall back to the
                    # virtual key's character.
                    char = ""
                    try:
                        state = (ctypes.c_ubyte * 256)()
                        user32.GetKeyboardState(ctypes.byref(state))
                        buf = ctypes.create_unicode_buffer(4)
                        if user32.ToUnicode(
                                vk, kb.scanCode, state, buf, 4, 0) > 0:
                            char = buf.value
                    except Exception:  # noqa: BLE001
                        char = ""
                    if not char and 32 <= vk <= 126:
                        char = chr(vk)
                    if char:
                        _emit(ObservedEvent(
                            kind="char", text=char,
                            window_title=title, source="keyboard"))
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        def _mouse_proc(n_code, w_param, l_param):
            if n_code >= 0 and w_param == WM_LBUTTONDOWN:
                ms = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                title = _window_title()
                name = ctype = None
                is_password = None
                resolver = observer._control_resolver
                try:
                    if resolver is not None:
                        resolved = resolver(ms.pt.x, ms.pt.y, title)
                        if resolved:
                            name, ctype, is_password = resolved
                except Exception:  # noqa: BLE001 — unresolved: ambiguous
                    name = ctype = None
                _emit(ObservedEvent(
                    kind="click", x=ms.pt.x, y=ms.pt.y,
                    window_title=title, control_name=name,
                    control_type=ctype, is_password_field=is_password,
                    source="mouse"))
            return user32.CallNextHookEx(None, n_code, w_param, l_param)

        kb_cb = HOOKPROC(_keyboard_proc)
        ms_cb = HOOKPROC(_mouse_proc)
        self._callbacks = [kb_cb, ms_cb]
        hkb = user32.SetWindowsHookExW(
            WH_KEYBOARD_LL, kb_cb, kernel32.GetModuleHandleW(None), 0)
        hms = user32.SetWindowsHookExW(
            WH_MOUSE_LL, ms_cb, kernel32.GetModuleHandleW(None), 0)
        if not hkb or not hms:
            for hook in (hkb, hms):
                if hook:
                    user32.UnhookWindowsHookEx(hook)
            raise RuntimeError("SetWindowsHookEx failed to install a hook")
        self._hooks = [hkb, hms]

        def _pump():
            # Poll the foreground window: a title/process change
            # is a focus event, and a new process is a launch.
            while not self._stop_event.is_set():
                try:
                    title = _window_title()
                    exe = ""
                    try:
                        pid = wintypes.DWORD(0)
                        hwnd = user32.GetForegroundWindow()
                        user32.GetWindowThreadProcessId(
                            hwnd, ctypes.byref(pid))
                        handle = kernel32.OpenProcess(
                            0x1000, False, pid.value)
                        if handle:
                            try:
                                size = wintypes.DWORD(260)
                                buf = ctypes.create_unicode_buffer(260)
                                kernel32.QueryFullProcessImageNameW(
                                    handle, 0, buf,
                                    ctypes.byref(size))
                                exe = (buf.value or "").rsplit("\\", 1)[-1]
                            finally:
                                kernel32.CloseHandle(handle)
                    except Exception:  # noqa: BLE001 — exe unknown
                        exe = ""
                    if (self._last_window is not None
                            and title != self._last_window):
                        if exe and exe != self._last_exe:
                            stem = exe.rsplit(".", 1)[0]
                            _emit(ObservedEvent(
                                kind="launch", app_name=stem,
                                window_title=title, source="window"))
                        else:
                            _emit(ObservedEvent(
                                kind="focus", window_title=title,
                                source="window"))
                    self._last_window = title
                    self._last_exe = exe
                except Exception:  # noqa: BLE001 — polling never dies
                    pass
                self._stop_event.wait(0.5)
            # Drain the message queue so the hook thread can exit.
            msg = wintypes.MSG()
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == 0x0012:  # WM_QUIT
                    break

        self._thread = threading.Thread(
            target=_pump, daemon=True, name="teach-observer")
        self._thread.start()


# ---------------------------------------------------------------------------
# The Mac observer (M3, Mac catch-up): poll, never tap.
# ---------------------------------------------------------------------------

_MAC_TEACH_LIMITS = (
    " On a Mac, teaching watches clicks and window changes "
    "only — keystrokes are not observed (macOS gives no "
    "keystroke stream without a system-wide event tap, which "
    "needs Input Monitoring and is out of scope), so spell out "
    "any typing or shortcuts with teach_record_sequence."
)


def _default_mac_control_resolver(x, y, window_title):
    """(name, type, is_password) for the AX element at (x, y),
    or None. Parses the backend's describe_point sentence
    ('"Save" (Button) in Notepad'); a sentence with no named
    control reads as None, which makes the click ambiguous
    (the session halts instead of guessing). A secure or
    password field reads as is_password=True. Never raises."""
    if x is None or y is None:
        return None
    try:
        from .desktop.uia_discover import describe_point

        desc = describe_point(int(x), int(y))
    except Exception:  # noqa: BLE001 — unresolved: ambiguous
        return None
    if not desc:
        return None
    match = re.match(r'^"([^"]+)"(?: \(([^)]+)\))?', str(desc))
    if not match:
        return None
    name = match.group(1)
    ctype = match.group(2)
    is_password = bool(ctype) and (
        "secure" in ctype.lower() or "password" in ctype.lower())
    return (name, ctype, is_password)


class MacInputObserver:
    """Poll-based macOS input + window-event observer.

    No CGEventTap: macOS gives no keystroke stream without a
    system-wide tap (Input Monitoring grant), so this observer
    polls the serving backend instead — foreground title and
    process (focus / launch events), cursor position, and the
    left button's HID state (click events on the rising edge).
    Keystrokes are NOT observed — the honest gap, surfaced in
    the teach session's start message (``_MAC_TEACH_LIMITS``)
    — so a Mac-taught routine can record clicks and window
    focus, never typing or shortcuts. The control resolver
    defaults to the AX tree at the click point (via
    describe_point); an unresolvable click is ambiguous and
    the session halts, exactly like the Windows observer.
    Nothing is observed before :meth:`start` or after
    :meth:`stop`."""

    def __init__(self, on_event, control_resolver=None,
                 backend=None, poll_s=0.5):
        self._on_event = on_event
        # control_resolver(x, y, window_title) -> (name, type, is_password)
        # or None. Default resolves via the AX tree lazily.
        self._control_resolver = control_resolver
        self._backend = backend
        self._poll_s = max(0.05, float(poll_s or 0.5))
        self._thread = None
        self._stop_event = threading.Event()
        self._running = False
        self._last_window = None
        self._last_proc = None
        self._last_down = False

    @property
    def running(self):
        return self._running

    def _serving_backend(self):
        if self._backend is not None:
            return self._backend
        try:
            from .platform import get_backend as _get_backend

            backend = _get_backend()
        except Exception:  # noqa: BLE001 — no backend here
            return None
        if backend is None or getattr(backend, "name", "") != "darwin":
            return None
        return backend

    def start(self):
        """Start polling. Returns "" on success, else the
        honest reason nothing is being watched."""
        if self._running:
            return ""
        if not sys.platform.startswith("darwin"):
            return OBSERVER_UNAVAILABLE_TEXT
        backend = self._serving_backend()
        if backend is None:
            return (
                "Live teaching couldn't start on this Mac: no "
                "macOS backend is serving, so there is no window "
                "or input source to watch. Nothing is being "
                "watched — spell the steps out instead."
            )
        self._backend = backend
        self._stop_event.clear()
        self._last_window = None
        self._last_proc = None
        self._last_down = False
        self._thread = threading.Thread(
            target=self._poll, daemon=True, name="teach-observer-mac")
        self._thread.start()
        self._running = True
        return ""

    def stop(self):
        """Stop polling. Always leaves nothing watched, even if
        start partially failed."""
        self._stop_event.set()
        self._running = False
        thread = self._thread
        self._thread = None
        if thread is not None:
            thread.join(timeout=5)
        self._stop_event.clear()

    def _emit(self, event):
        try:
            self._on_event(event)
        except Exception:  # noqa: BLE001 — observer never breaks input
            pass

    def _poll(self):
        backend = self._backend
        while not self._stop_event.is_set():
            try:
                title = backend.foreground_title() or ""
            except Exception:  # noqa: BLE001 — polling never dies
                title = ""
            try:
                proc = backend.foreground_process_name() or ""
            except Exception:  # noqa: BLE001 — polling never dies
                proc = ""
            if (self._last_window is not None
                    and title != self._last_window):
                if proc and proc != self._last_proc:
                    stem = proc
                    if stem.lower().endswith(".app"):
                        stem = stem[:-4]
                    self._emit(ObservedEvent(
                        kind="launch", app_name=stem,
                        window_title=title, source="window"))
                else:
                    self._emit(ObservedEvent(
                        kind="focus", window_title=title,
                        source="window"))
            self._last_window = title
            self._last_proc = proc
            try:
                down = backend.mouse_button_state("left")
            except Exception:  # noqa: BLE001 — unreadable: no edge
                down = None
            if down is True and not self._last_down:
                # Rising edge: the click lands where the cursor
                # is right now.
                pos = None
                try:
                    pos = backend.cursor_position()
                except Exception:  # noqa: BLE001 — position unknown
                    pos = None
                x = y = None
                if pos is not None:
                    try:
                        x, y = int(pos[0]), int(pos[1])
                    except (TypeError, ValueError, IndexError):
                        x = y = None
                name = ctype = None
                is_password = None
                resolver = (self._control_resolver
                            or _default_mac_control_resolver)
                try:
                    resolved = resolver(x, y, title) \
                        if x is not None else None
                    if resolved:
                        name, ctype, is_password = resolved
                except Exception:  # noqa: BLE001 — unresolved: ambiguous
                    name = ctype = None
                self._emit(ObservedEvent(
                    kind="click", x=x, y=y, window_title=title,
                    control_name=name, control_type=ctype,
                    is_password_field=is_password, source="mouse"))
            if down is not None:
                self._last_down = bool(down)
            self._stop_event.wait(self._poll_s)


def _default_observer_factory():
    """The observer class for this host: MacInputObserver on
    darwin, WindowsInputObserver elsewhere (its start() refuses
    honestly off Windows — Linux behaviour unchanged)."""
    if sys.platform.startswith("darwin"):
        return MacInputObserver
    return WindowsInputObserver


# ---------------------------------------------------------------------------
# Teach session: observer + mapper + validation + routine store
# ---------------------------------------------------------------------------

class TeachSession:
    """One explicit teach session.

    Owns the observer, buffers typed characters into type steps,
    maps every other event through :func:`map_event_to_step`, and
    on :meth:`stop` validates the mapped steps and saves them as
    a routine via the existing routine store. Only one session
    may be active at a time (module-level singleton below
    enforces it for the typed entry; direct instances are
    independent and testable).
    """

    def __init__(self, name="taught routine", *, observer=None,
                 observer_factory=None, password_probe=None,
                 save_routine_fn=None):
        self.name = (name or "").strip() or "taught routine"
        self._observer = observer
        # M3 (Mac catch-up): the observer for this host —
        # MacInputObserver on darwin (poll-based, no tap),
        # WindowsInputObserver elsewhere. An explicit factory
        # still wins (tests inject fakes here).
        self._observer_factory = (observer_factory
                                  or _default_observer_factory())
        self._password_probe = password_probe or _default_password_probe
        self._save_routine_fn = save_routine_fn
        self.active = False
        self.steps = []
        self._type_buffer = ""
        self._type_window = ""
        self._type_control = None
        self._last_reason = ""

    # -- lifecycle ------------------------------------------------------
    def start(self):
        """Start observing. Returns "" on success, else the honest
        reason no session started (and nothing is observed)."""
        if self.active:
            return "Teaching is already on — say 'stop teaching' first."
        observer = self._observer
        if observer is None:
            observer = self._observer_factory(self.feed)
        self._observer = observer
        problem = observer.start()
        if problem:
            self._observer = None
            return problem
        self.active = True
        self.steps = []
        self._type_buffer = ""
        return ""

    def stop(self, name=None):
        """End the session, validate, and save as a routine.

        Returns the plain-words outcome: the save receipt on
        success, or the exact reason nothing was saved. The
        observer is always stopped, even when validation fails,
        and the raw type buffer is always discarded afterwards.
        """
        if not self.active:
            return "Teaching isn't on — say 'teach me' to start."
        self.active = False
        observer = self._observer
        self._observer = None
        if observer is not None:
            try:
                observer.stop()
            except Exception:  # noqa: BLE001 — stop never breaks the outcome
                pass
        flush_reason = self._flush_type_buffer()
        if flush_reason:
            # The flush itself refused (password / credential):
            # the session is over and its reason is the outcome.
            self.steps = []
            self._type_buffer = ""
            return flush_reason
        steps = list(self.steps)
        self.steps = []
        self._type_buffer = ""
        if not steps:
            return (
                "Stopped teaching, but nothing was recorded to save "
                "— no clicks, typing, or shortcuts were observed. "
                "Do the task on screen while teaching is on, then "
                "say 'stop teaching'."
            )
        problems = validate_taught_steps(steps)
        if problems:
            detail = "; ".join(problems)
            return (
                "Stopped teaching, but the routine was NOT saved: "
                f"{detail}. Do the task again while teaching is on."
            )
        routine_name = (name or "").strip() or self.name
        actions = [{"tool": s["tool"], "args": dict(s["args"])}
                   for s in steps]
        save = self._save_routine_fn
        if save is None:
            from .brain.planner_routines import save_routine as save
        result = save(routine_name, actions)
        if not (isinstance(result, str)
                and result.startswith(f"Routine '{routine_name}'")):
            return (
                "Stopped teaching, but the routine could not be "
                f"saved: {result}"
            )
        return (
            f"{result} Replay it by voice with 'run routine "
            f"{routine_name}' — every step asks first and is "
            "checked before the next runs."
        )

    def cancel(self):
        """End the session and discard everything, saving nothing."""
        if not self.active:
            return "Teaching isn't on — nothing to cancel."
        self.active = False
        observer = self._observer
        self._observer = None
        if observer is not None:
            try:
                observer.stop()
            except Exception:  # noqa: BLE001
                pass
        self.steps = []
        self._type_buffer = ""
        return "Teaching cancelled — nothing was recorded or saved."

    # -- event intake ---------------------------------------------------
    def feed(self, event):
        """Handle one observed event. Returns "" normally, or the
        reason teaching stopped (password, credential, ambiguous
        event) — in which case the session is over and nothing
        from it is saved."""
        if not self.active:
            return ""
        if not isinstance(event, ObservedEvent):
            return ""
        if event.is_password_field:
            return self._refuse(PASSWORD_TEACH_REFUSAL)
        kind = (event.kind or "").strip().lower()
        if kind == "char":
            if event.text:
                if self._type_buffer and (
                        event.window_title != self._type_window):
                    self._flush_type_buffer()
                self._type_buffer += event.text
                self._type_window = event.window_title or ""
                self._type_control = event.control_name
            return ""
        # Any non-char event flushes pending typing first, so the
        # type step lands before the click/hotkey that followed it.
        flush_reason = self._flush_type_buffer()
        if flush_reason:
            return flush_reason
        step, halt = map_event_to_step(event)
        if halt:
            return self._halt(halt)
        if step is not None:
            self.steps.append(step)
        return ""

    def _flush_type_buffer(self):
        """Turn buffered characters into one type step (or refuse
        it). The password guard and the credential check run here,
        before anything is recorded."""
        text = self._type_buffer
        self._type_buffer = ""
        if not text:
            return ""
        blocked = None
        try:
            blocked = self._password_probe()
        except Exception:  # noqa: BLE001 — probe down: refuse, never record blind
            blocked = "password guard unavailable"
        if blocked:
            return self._refuse(PASSWORD_TEACH_REFUSAL)
        if _looks_like_credential_text(text):
            return self._refuse(CREDENTIAL_TEACH_REFUSAL)
        event = ObservedEvent(
            kind="type", text=text, window_title=self._type_window,
            control_name=self._type_control, source="keyboard")
        step, halt = map_event_to_step(event)
        if halt:
            return self._halt(halt)
        if step is not None:
            self.steps.append(step)
        self._type_window = ""
        self._type_control = None
        return ""

    def _refuse(self, reason):
        """End the session for a password/credential refusal and
        discard everything — nothing from this session is saved."""
        self._end_silently()
        self._last_reason = reason
        return reason

    def _halt(self, reason):
        """End the session for an ambiguous event and discard the
        unvalidated steps — nothing is saved."""
        self._end_silently()
        self._last_reason = reason
        return reason

    def _end_silently(self):
        self.active = False
        observer = self._observer
        self._observer = None
        if observer is not None:
            try:
                observer.stop()
            except Exception:  # noqa: BLE001
                pass
        self.steps = []
        self._type_buffer = ""
        self._type_window = ""
        self._type_control = None


# ---------------------------------------------------------------------------
# Typed entry: "teach me" / "stop teaching" (module-level session)
# ---------------------------------------------------------------------------

_SESSION = None

_TEACH_START_RES = (
    re.compile(r"^(teach me|start teaching|watch me do this|"
               r"record me doing this)\b\s*(?:as\s+(.+))?$",
               re.IGNORECASE),
    re.compile(r"^teach me (?:to|how to)\b.*$", re.IGNORECASE),
)
_TEACH_STOP_RE = re.compile(
    r"^(stop teaching|stop recording|done teaching|finish teaching)"
    r"\b\s*(?:as\s+(.+))?$", re.IGNORECASE)
_TEACH_CANCEL_RE = re.compile(
    r"^cancel teaching$", re.IGNORECASE)


def matches_teach_command(text):
    """Parse a typed teach command.

    Returns ``("start", name)``, ``("stop", name)``,
    ``("cancel", None)``, or None. A name comes only from an
    explicit ``as <name>`` suffix — "teach me to open Notepad"
    is a description, not a routine name, so it starts a session
    under the default name.
    """
    cleaned = " ".join(str(text or "").strip().split())
    if not cleaned:
        return None
    if _TEACH_CANCEL_RE.match(cleaned):
        return ("cancel", None)
    match = _TEACH_STOP_RE.match(cleaned)
    if match:
        return ("stop", (match.group(2) or "").strip() or None)
    match = _TEACH_START_RES[0].match(cleaned)
    if match:
        return ("start", (match.group(2) or "").strip() or None)
    if _TEACH_START_RES[1].match(cleaned):
        return ("start", None)
    return None


def teach_session_active():
    return bool(_SESSION is not None and _SESSION.active)


def start_teach_session(name=None):
    """Start the module-level teach session. Returns the
    plain-words outcome for the chat."""
    global _SESSION
    if _SESSION is not None and _SESSION.active:
        return "Teaching is already on — say 'stop teaching' first."
    _SESSION = TeachSession(name or "taught routine")
    problem = _SESSION.start()
    if problem:
        _SESSION = None
        return problem
    # M3: on a Mac the start message must not promise typing
    # and shortcuts — the observer watches clicks and window
    # changes only, and the limits note says so.
    limits = ""
    if isinstance(_SESSION._observer, MacInputObserver):
        limits = _MAC_TEACH_LIMITS
    return (
        "Teaching is on — do the task once on screen and I'll "
        "record each click, typing, and shortcut as a step. Say "
        "'stop teaching' when you're done, and I'll save it as a "
        "routine you can replay by voice. I never record "
        "passwords: typing into a password field stops teaching "
        "and saves nothing." + limits
    )


def stop_teach_session(name=None):
    """Stop the module-level teach session, validate, and save."""
    global _SESSION
    if _SESSION is None or not _SESSION.active:
        return "Teaching isn't on — say 'teach me' to start."
    result = _SESSION.stop(name=name)
    _SESSION = None
    return result


def cancel_teach_session():
    """Cancel the module-level teach session, saving nothing."""
    global _SESSION
    if _SESSION is None or not _SESSION.active:
        return "Teaching isn't on — nothing to cancel."
    result = _SESSION.cancel()
    _SESSION = None
    return result


def replay_taught_routine(name):
    """Replay a taught routine through the existing routine path
    (``run_routine`` — same trust layer, same gates, halts on
    failure). Returns the routine run's plain-words receipt."""
    from .brain.planner_routines import run_routine
    return run_routine(name)
