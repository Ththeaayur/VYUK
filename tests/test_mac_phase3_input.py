"""Mac Phase 3d — Quartz input engine (tests/test_mac_phase3_input.py).

Covers what Phase 3d wired, headless, on Linux with faked pyobjc
frameworks injected into ``MacNative`` — no real Mac exists
(D-MAC-6), so a live Mac run of the CGEvent keyboard/mouse posts,
the trust probe, the Retina pixel↔point conversion and the
takeover guard stays UNVERIFIED; these tests prove the seam's
SHAPE: the Unicode-string typing path (not keycodes), the
hotkey down/up pairs with modifiers released in a ``finally``,
the cmd-vs-ctrl mapping, unknown keys refused by name, the
glide steps + final position, click down/up counts, scroll
wheel direction/axis, drag holding the button across steps and
releasing on takeover abort, the pixel conversion at scale 2.0,
the trust gate (untrusted → undeliverable with the Settings path;
probe unavailable → fail-closed), the ``set_value`` focus-and-type
fallback, and the AVFoundation microphone probe.

Hermetic by construction: the fake frameworks are plain namespaces
(no ``sys.modules`` patching of real modules except the
AVFoundation mic-probe tests, which inject a fake module and let
``monkeypatch`` remove it; no filesystem, no network); the
backend-level tests monkeypatch ``MacNative._load_frameworks`` so
``MacBackend``'s lazy provider sees the fakes, the way the Phase
3a/3b/3c tests do. Phase 1/2/3a/3b/3c test files are untouched.

Assumed conversion, pinned by the cursor/move tests: a true pixel
``(x, y)`` becomes the Quartz point ``(x / scale,
main_height_points − y / scale)`` — flip-Y about the main
display's top edge, scaled by the MAIN display's backing scale
(2.0 here). Mixed-scale multi-display setups are approximated
with that one scale, and the conversion is UNVERIFIED on a real
Mac.
"""

import sys
import types

import pytest

from core.macos_permissions import permission_inventory
from core.platform._macos_native import MacNative
from core.platform.macos import MacBackend


# ----------------------------------------------------------------------
# Fake pyobjc frameworks (3b/3c pattern, extended for CGEvent)
# ----------------------------------------------------------------------

def _window(number, title, pid=100, owner="Safari",
            bounds=(10, 20, 100, 50), layer=0, onscreen=True):
    """One CGWindowListCopyWindowInfo entry."""
    entry = {
        "kCGWindowNumber": number,
        "kCGWindowOwnerPID": pid,
        "kCGWindowOwnerName": owner,
        "kCGWindowBounds": {"X": bounds[0], "Y": bounds[1],
                            "Width": bounds[2], "Height": bounds[3]},
        "kCGWindowLayer": layer,
        "kCGWindowIsOnscreen": onscreen,
    }
    if title is not None:
        entry["kCGWindowName"] = title
    return entry


class _FakeEvent:
    """One posted Quartz event: ``kind`` plus the fields the fake
    API set on it (``keycode``/``down``/``flags``/``unicode`` for
    keyboard events, ``event_type``/``point``/``button`` for mouse
    events, ``units``/``wheel_count``/``wheel1``/``wheel2`` for
    scroll events)."""

    def __init__(self, kind, **fields):
        self.kind = kind
        self.flags = 0
        self.unicode = None
        self.__dict__.update(fields)


class _FakeQuartz:
    """A fake Quartz module: main-display geometry, the window
    list, and the CGEvent keyboard/mouse/scroll API with a
    simulated cursor (in Quartz points). Posted events land in
    ``posted`` as (tap, event) pairs; mouse-moved/dragged events
    move the simulated cursor, so the provider's takeover guard
    can be exercised. ``takeover_after`` / ``takeover_point``
    teleport the cursor after that many posts (a human grabbing
    the mouse mid-glide). ``fail_keycodes`` makes creating a key
    event for that keycode raise (a mid-combo failure)."""

    def __init__(self, *, main_bounds=(0, 0, 1440, 900), scale=2.0,
                 windows=None, cursor_points=(0, 0)):
        self.main_bounds = main_bounds
        self.scale = scale
        self.windows = list(windows or [])
        self.cursor = tuple(cursor_points)
        self.posted = []  # [(tap, _FakeEvent)]
        self.fail_keycodes = set()
        self.takeover_after = None
        self.takeover_point = None
        self.kCGWindowListOptionOnScreenOnly = 1
        self.kCGNullWindowID = 0
        self.kCGHIDEventTap = 0
        self.kCGEventMouseMoved = 5
        self.kCGEventLeftMouseDown = 1
        self.kCGEventLeftMouseUp = 2
        self.kCGEventRightMouseDown = 3
        self.kCGEventRightMouseUp = 4
        self.kCGEventOtherMouseDown = 25
        self.kCGEventOtherMouseUp = 26
        self.kCGEventLeftMouseDragged = 6
        self.kCGEventRightMouseDragged = 7
        self.kCGEventOtherMouseDragged = 27
        self.kCGMouseButtonLeft = 0
        self.kCGMouseButtonRight = 1
        self.kCGMouseButtonCenter = 2
        self.kCGScrollEventUnitLine = 0
        self.kCGEventFlagMaskShift = 1 << 17
        self.kCGEventFlagMaskControl = 1 << 18
        self.kCGEventFlagMaskAlternate = 1 << 19
        self.kCGEventFlagMaskCommand = 1 << 20
        self.CGPreflightScreenCaptureAccess = lambda: True

    # -- geometry / window list (3a/3b shape) --

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, display_id):
        return self.main_bounds

    def CGDisplayPixelsWide(self, display_id):
        return int(round(self.main_bounds[2] * self.scale))

    def CGDisplayPixelsHigh(self, display_id):
        return int(round(self.main_bounds[3] * self.scale))

    def CGWindowListCopyWindowInfo(self, option, window_id):
        return list(self.windows)

    # -- keyboard --

    def CGEventCreateKeyboardEvent(self, source, keycode, key_down):
        if int(keycode) in self.fail_keycodes:
            raise RuntimeError("fake key event refused")
        return _FakeEvent("keyboard", keycode=int(keycode),
                          down=bool(key_down))

    def CGEventKeyboardSetUnicodeString(self, event, length, string):
        event.unicode = string

    def CGEventSetFlags(self, event, flags):
        event.flags = int(flags)

    # -- mouse / scroll --

    def CGEventCreateMouseEvent(self, source, event_type, point,
                                button):
        return _FakeEvent(
            "mouse", event_type=int(event_type),
            point=(float(point[0]), float(point[1])),
            button=int(button))

    def CGEventCreateScrollWheelEvent(self, source, units, wheel_count,
                                      wheel1, wheel2=None):
        return _FakeEvent("scroll", units=int(units),
                          wheel_count=int(wheel_count), wheel1=wheel1,
                          wheel2=wheel2)

    def CGEventCreate(self, source):
        return _FakeEvent("null")

    def CGEventGetLocation(self, event):
        return self.cursor

    def CGEventPost(self, tap, event):
        self.posted.append((tap, event))
        if event.kind == "mouse" and event.event_type in (
                self.kCGEventMouseMoved,
                self.kCGEventLeftMouseDragged,
                self.kCGEventRightMouseDragged,
                self.kCGEventOtherMouseDragged):
            self.cursor = event.point
        if (self.takeover_after is not None
                and len(self.posted) >= self.takeover_after
                and self.takeover_point is not None):
            self.cursor = tuple(self.takeover_point)
            self.takeover_after = None  # teleport once

    # -- posted-event views --

    def keyboard_events(self):
        return [event for _tap, event in self.posted
                if event.kind == "keyboard"]

    def mouse_events(self):
        return [event for _tap, event in self.posted
                if event.kind == "mouse"]

    def scroll_events(self):
        return [event for _tap, event in self.posted
                if event.kind == "scroll"]


class _FakeAXElement:
    """A stand-in AXUIElement: attributes are a plain dict.
    An attribute that is absent is unreadable (kAXErrorNoValue)."""

    def __init__(self, attrs=None):
        self.attrs = dict(attrs or {})


def _ax_el(role=None, title=None, description=None, pos=None,
           size=None, children=None, enabled=None, hidden=None,
           value=None):
    """An AX element with only the given attributes present, so
    an omitted attribute reads as unreadable, not as a default."""
    attrs = {}
    if role is not None:
        attrs["AXRole"] = role
    if title is not None:
        attrs["AXTitle"] = title
    if description is not None:
        attrs["AXDescription"] = description
    if pos is not None:
        attrs["AXPosition"] = pos
    if size is not None:
        attrs["AXSize"] = size
    if children is not None:
        attrs["AXChildren"] = list(children)
    if enabled is not None:
        attrs["AXEnabled"] = enabled
    if hidden is not None:
        attrs["AXHidden"] = hidden
    if value is not None:
        attrs["AXValue"] = value
    return _FakeAXElement(attrs)


class _FakeAppServices:
    """A fake ApplicationServices: AX attribute reads/writes/
    actions over _FakeAXElement dicts, the trust probe, the
    system-wide element, and the AX constants as their real
    CFString values.

    ``unsettable`` are elements whose ``kAXValueAttribute`` set
    fails (an unsupported field — the ``set_value`` fallback
    case); ``unfocusable`` are elements whose ``kAXFocusedAttribute``
    set fails. ``pressed`` records every element a press landed
    on."""

    def __init__(self, *, trusted=True, app_elements=None,
                 system_wide=None):
        self.trusted = trusted
        self.app_elements = dict(app_elements or {})
        self.system_wide = system_wide
        self.calls = []
        self.pressed = []
        self.unsettable = set()
        self.unfocusable = set()
        self.kAXFocusedWindowAttribute = "AXFocusedWindow"
        self.kAXWindowsAttribute = "AXWindows"
        self.kAXTitleAttribute = "AXTitle"
        self.kAXPositionAttribute = "AXPosition"
        self.kAXSizeAttribute = "AXSize"
        self.kAXMinimizedAttribute = "AXMinimized"
        self.kAXCloseButtonAttribute = "AXCloseButton"
        self.kAXRaiseAction = "AXRaise"
        self.kAXPressAction = "AXPress"
        self.kAXChildrenAttribute = "AXChildren"
        self.kAXDescriptionAttribute = "AXDescription"
        self.kAXRoleAttribute = "AXRole"
        self.kAXEnabledAttribute = "AXEnabled"
        self.kAXHiddenAttribute = "AXHidden"
        self.kAXValueAttribute = "AXValue"
        self.kAXFocusedAttribute = "AXFocused"
        self.kAXFocusedUIElementAttribute = "AXFocusedUIElement"

    def AXIsProcessTrusted(self):
        return self.trusted

    def AXUIElementCreateApplication(self, pid):
        return self.app_elements.get(int(pid))

    def AXUIElementCreateSystemWide(self):
        return self.system_wide

    def AXUIElementCopyAttributeValue(self, element, attr):
        self.calls.append(("copy", attr))
        if element is None:
            return (1, None)
        if attr not in element.attrs:
            return (2, None)  # kAXErrorNoValue
        return (0, element.attrs[attr])

    def AXUIElementSetAttributeValue(self, element, attr, value):
        self.calls.append(("set", attr, value))
        if attr == "AXValue" and element in self.unsettable:
            return 1  # kAXErrorFailure — unsupported attribute
        if attr == "AXFocused" and element in self.unfocusable:
            return 1
        element.attrs[attr] = value
        return 0

    def AXUIElementPerformAction(self, element, action):
        self.calls.append(("perform", action))
        self.pressed.append(element)
        return 0


class _FakeRunningApp:
    """A stand-in NSRunningApplication."""

    def __init__(self, name, pid, *, active=False, bundle=None):
        self._name = name
        self._pid = pid
        self._active = active
        self.bundle = bundle or f"com.example.{name.lower()}"

    def localizedName(self):
        return self._name

    def bundleIdentifier(self):
        return self.bundle

    def processIdentifier(self):
        return self._pid

    def isActive(self):
        return self._active


class _FakeWorkspace:
    def __init__(self, apps, frontmost=None):
        self.apps = list(apps)
        self._frontmost = frontmost

    def frontmostApplication(self):
        return self._frontmost

    def runningApplications(self):
        return list(self.apps)


class _WorkspaceHolder:
    """Stands in for the NSWorkspace class: sharedWorkspace()."""

    def __init__(self, workspace):
        self._workspace = workspace

    def sharedWorkspace(self):
        return self._workspace


def _fake_frameworks(quartz, appkit=None, services=None):
    return types.SimpleNamespace(
        Quartz=quartz, AppKit=appkit, ApplicationServices=services)


def _fake_appkit(workspace):
    return types.SimpleNamespace(NSWorkspace=_WorkspaceHolder(workspace))


def _patch_frameworks(monkeypatch, frameworks):
    """Make every MacNative load the given fake frameworks."""
    monkeypatch.setattr(
        MacNative, "_load_frameworks",
        lambda self: (frameworks, ""))


def _ax_app(windows, focused=None):
    """An AX application element holding ``windows``."""
    element = _FakeAXElement({"AXWindows": list(windows)})
    if focused is not None:
        element.attrs["AXFocusedWindow"] = focused
    return element


# ----------------------------------------------------------------------
# The fake desktop: Safari "Start Page" (window 42) with a text
# field, a password field, and a role-less field
# ----------------------------------------------------------------------

def _setup(*, scale=2.0, trusted=True, services=None,
           cursor_points=(0, 900), focused="username",
           unsettable=(), unfocusable=()):
    """Returns (provider, quartz, services, elements, frameworks).
    The fake cursor defaults to Quartz (0, 900) points — pixel
    (0, 0), the top-left — the natural start for glide tests.
    The provider glides in 4 steps with no sleep (fast,
    deterministic tests); the backend-level tests use the
    provider defaults."""
    quartz = _FakeQuartz(
        scale=scale, cursor_points=cursor_points,
        windows=[_window(42, "Start Page", pid=100, owner="Safari")])
    username = _ax_el("AXTextField", "Username", pos=(10, 32),
                      size=(60, 8), value="aayur")
    password = _ax_el("AXSecureTextField", "Password", pos=(10, 42),
                      size=(60, 8))
    mystery = _ax_el(None, "Mystery", pos=(10, 52), size=(60, 8))
    window = _ax_el("AXWindow", "Start Page", pos=(10, 20),
                    size=(100, 50),
                    children=[username, password, mystery])
    elements = {"window": window, "username": username,
                "password": password, "mystery": mystery}
    system_wide = _FakeAXElement({})
    if focused is not None:
        system_wide.attrs["AXFocusedUIElement"] = elements[focused]
    if services is None:
        services = _FakeAppServices(
            trusted=trusted,
            app_elements={100: _ax_app([window], focused=window)},
            system_wide=system_wide)
    for name in unsettable:
        services.unsettable.add(elements[name])
    for name in unfocusable:
        services.unfocusable.add(elements[name])
    safari = _FakeRunningApp("Safari", 100, active=True)
    workspace = _FakeWorkspace([safari], frontmost=safari)
    frameworks = _fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services)
    provider = MacNative(frameworks=frameworks)
    provider._INPUT_GLIDE_STEPS = 4
    provider._INPUT_GLIDE_STEP_SLEEP = 0
    return provider, quartz, services, elements, frameworks


def _backend_setup(monkeypatch, **kwargs):
    """A MacBackend whose lazy provider sees the fakes, plus the
    setup tuple. Returns (backend, provider, quartz, services,
    elements) — provider here is the setup's own instance (the
    backend builds its own against the same fakes, so the shared
    Quartz records the backend's posts too)."""
    provider, quartz, services, elements, frameworks = _setup(**kwargs)
    _patch_frameworks(monkeypatch, frameworks)
    return MacBackend(), provider, quartz, services, elements


def _by_name(node, name):
    """The first dict in a walked tree with the given name."""
    if node is None:
        return None
    if node.get("name") == name:
        return node
    for child in node.get("children") or []:
        found = _by_name(child, name)
        if found is not None:
            return found
    return None


SETTINGS_PATH = "System Settings → Privacy & Security → Accessibility"


# ----------------------------------------------------------------------
# type_text — the Unicode-string path
# ----------------------------------------------------------------------

def test_type_text_posts_unicode_pairs_not_keycodes():
    """Each character is one down/up pair carrying the character
    in the Unicode string (keycode 0, a placeholder) — never a
    VK-code table. The tap is kCGHIDEventTap (0)."""
    provider, quartz, _s, _els, _fw = _setup()
    receipt = provider.input_type_text("héllo")
    assert receipt == ("Typed 5 character(s) into the focused app. "
                       "It went to: Start Page.")
    assert "héllo" not in receipt
    keys = quartz.keyboard_events()
    assert len(keys) == 10
    assert [event.unicode for event in keys] == [
        "h", "h", "é", "é", "l", "l", "l", "l", "o", "o"]
    assert [event.down for event in keys] == [
        True, False] * 5
    assert all(event.keycode == 0 for event in keys)
    assert all(tap == 0 for tap, _event in quartz.posted)


def test_type_text_receipt_counts_without_destination_when_unknown():
    """No AppKit workspace → no foreground title → the receipt
    is the count alone, never an invented destination."""
    quartz = _FakeQuartz()
    services = _FakeAppServices(trusted=True, system_wide=None)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=None, services=services))
    assert provider.input_type_text("ab") == (
        "Typed 2 character(s) into the focused app.")


def test_type_text_empty_and_none_are_refusals():
    provider, quartz, _s, _els, _fw = _setup()
    assert provider.input_type_text("") == (
        "Nothing to type: text was empty.")
    assert provider.input_type_text(None) == (
        "Nothing to type: no text was given.")
    assert quartz.posted == []


def test_type_text_direct_call_refuses_password_field():
    """The direct-call password gate: the focused field is a
    secure text field, so nothing is typed and nothing posts."""
    provider, quartz, _s, _els, _fw = _setup(focused="password")
    assert provider.input_type_text("secret") == (
        "That's a password field — passwords are yours to type, "
        "I won't.")
    assert quartz.posted == []


def test_type_text_direct_call_refuses_unknown_verdict():
    """The focused field's role cannot be read (UNKNOWN) — the
    direct call refuses rather than risk typing into a password
    field."""
    provider, quartz, _s, _els, _fw = _setup(focused="mystery")
    assert provider.input_type_text("secret") == (
        "I can't verify the focused field isn't a password field, "
        "so I won't type into it.")
    assert quartz.posted == []


def test_type_text_direct_call_proceeds_with_no_focused_element():
    """No focused element is known (no verdict to gate on) — the
    direct call proceeds, the mixin parity."""
    provider, quartz, _s, _els, _fw = _setup(focused=None)
    assert provider.input_type_text("ab") == (
        "Typed 2 character(s) into the focused app. "
        "It went to: Start Page.")
    assert len(quartz.keyboard_events()) == 4


# ----------------------------------------------------------------------
# press_hotkey
# ----------------------------------------------------------------------

def test_press_hotkey_cmd_combo_posts_down_up_with_flags():
    """cmd+c: modifier down (flags = Command), key down/up
    (keycode 8, flags = Command), modifier up (flags = 0)."""
    provider, quartz, _s, _els, _fw = _setup()
    assert provider.input_press_hotkey("cmd+c") == "Pressed hotkey: cmd+c"
    keys = quartz.keyboard_events()
    assert [(event.keycode, event.down, event.flags) for event in keys] == [
        (55, True, 1 << 20),
        (8, True, 1 << 20),
        (8, False, 1 << 20),
        (55, False, 0),
    ]


def test_press_hotkey_ctrl_is_control_not_command():
    """ctrl and cmd are different keys with different flags:
    ctrl → Control (keycode 59, 1<<18), cmd → Command (55,
    1<<20). They are never conflated."""
    provider, quartz, _s, _els, _fw = _setup()
    provider.input_press_hotkey("ctrl+c")
    keys = quartz.keyboard_events()
    assert (keys[0].keycode, keys[0].flags) == (59, 1 << 18)
    assert (keys[1].keycode, keys[1].flags) == (8, 1 << 18)
    assert (keys[3].keycode, keys[3].flags) == (59, 0)

    provider2, quartz2, _s2, _els2, _fw2 = _setup()
    provider2.input_press_hotkey("cmd+c")
    keys2 = quartz2.keyboard_events()
    assert (keys2[0].keycode, keys2[0].flags) == (55, 1 << 20)
    assert (keys2[1].keycode, keys2[1].flags) == (8, 1 << 20)


def test_press_hotkey_named_keys_and_shift_combo():
    """return resolves to keycode 36; shift+1 resolves the "1"
    key (18) with the Shift flag."""
    provider, quartz, _s, _els, _fw = _setup()
    assert provider.input_press_hotkey("return") == (
        "Pressed hotkey: return")
    keys = quartz.keyboard_events()
    assert [(event.keycode, event.down) for event in keys] == [
        (36, True), (36, False)]
    assert provider.input_press_hotkey("shift+1") == (
        "Pressed hotkey: shift+1")
    keys = quartz.keyboard_events()[2:]
    assert [(event.keycode, event.down, event.flags)
            for event in keys] == [
        (56, True, 1 << 17),
        (18, True, 1 << 17),
        (18, False, 1 << 17),
        (56, False, 0),
    ]


def test_press_hotkey_unknown_key_refused_by_name():
    """An unknown key is refused BY NAME, handled — it never
    falls through to the unavailable sentence, and nothing posts."""
    provider, quartz, _s, _els, _fw = _setup()
    receipt = provider.input_press_hotkey("cmd+hyper")
    assert "Unknown key: 'hyper'" in receipt
    assert "nothing was pressed" in receipt
    assert quartz.posted == []
    handled, result = provider.input("press_hotkey", "cmd+hyper")
    assert handled is True
    assert "Unknown key: 'hyper'" in result


def test_press_hotkey_modifiers_released_when_key_down_raises():
    """The key-down raises mid-combo (fake refuses keycode 8):
    the modifier is STILL released — the ups live in a finally.
    The receipt names the failure and does not claim success."""
    provider, quartz, _s, _els, _fw = _setup()
    quartz.fail_keycodes = {8}
    receipt = provider.input_press_hotkey("cmd+c")
    assert receipt.startswith("Could not press hotkey 'cmd+c'")
    assert "Pressed hotkey: cmd+c" not in receipt
    keys = quartz.keyboard_events()
    downs = [event for event in keys
             if event.keycode == 55 and event.down]
    ups = [event for event in keys
           if event.keycode == 55 and not event.down]
    assert len(downs) == 1 and len(ups) == 1
    assert ups[0].flags == 0


def test_press_hotkey_modifiers_only_and_unicode_fallback():
    """A modifiers-only combo presses and releases the modifier;
    a character with no US keycode ('€') goes through the
    Unicode-string event."""
    provider, quartz, _s, _els, _fw = _setup()
    assert provider.input_press_hotkey("cmd") == "Pressed hotkey: cmd"
    keys = quartz.keyboard_events()
    assert [(event.keycode, event.down) for event in keys] == [
        (55, True), (55, False)]
    assert provider.input_press_hotkey("€") == "Pressed hotkey: €"
    keys = quartz.keyboard_events()[2:]
    assert len(keys) == 2
    assert all(event.keycode == 0 and event.unicode == "€"
               for event in keys)


def test_press_hotkey_two_non_modifier_keys_refused():
    provider, quartz, _s, _els, _fw = _setup()
    receipt = provider.input_press_hotkey("a+b")
    assert "more than one non-modifier key" in receipt
    assert quartz.posted == []


# ----------------------------------------------------------------------
# Mouse — move / click / scroll / drag
# ----------------------------------------------------------------------

def test_move_glide_steps_and_final_position():
    """4-step glide from (0, 0) to (400, 200) px at scale 2.0 on a
    900pt-high display: the posted Quartz points are
    (x/2, 900 − y/2), the last one is the target, and the
    simulated cursor ends there."""
    provider, quartz, _s, _els, _fw = _setup()
    assert provider.input_move(400, 200) == "Moved cursor to (400, 200)."
    moved = [event for event in quartz.mouse_events()
             if event.event_type == 5]
    assert [event.point for event in moved] == [
        (50.0, 875.0), (100.0, 850.0), (150.0, 825.0), (200.0, 800.0)]
    assert quartz.cursor == (200.0, 800.0)


def test_move_takeover_aborts_honestly():
    """A human grabs the mouse after the 2nd glide step (the fake
    teleports the cursor to (500, 500) px): the glide aborts
    before the 3rd step and says where it stopped."""
    provider, quartz, _s, _els, _fw = _setup()
    quartz.takeover_after = 2
    quartz.takeover_point = (250, 650)  # (500, 500) px at scale 2.0
    receipt = provider.input_move(400, 200)
    assert receipt == ("Mouse move stopped at (500, 500) — the mouse "
                       "moved somewhere else mid-glide, so the move was "
                       "aborted rather than fighting for control.")
    moved = [event for event in quartz.mouse_events()
             if event.event_type == 5]
    assert len(moved) == 2


def test_click_single_double_and_right():
    """Glide-then-click: a single click is one down/up pair, a
    double-click is two pairs, and the receipts name the
    button/count/point."""
    provider, quartz, _s, _els, _fw = _setup()
    assert provider.input_click("left", 1, 400, 200) == (
        "Clicked at (400, 200) with the left button.")
    events = quartz.mouse_events()
    assert [event.event_type for event in events[-2:]] == [1, 2]
    assert events[-2].point == (200.0, 800.0)

    provider2, quartz2, _s2, _els2, _fw2 = _setup()
    assert provider2.input_click("left", 2, 400, 200) == (
        "Double-clicked at (400, 200) with the left button.")
    events2 = quartz2.mouse_events()
    assert [event.event_type for event in events2[-4:]] == [1, 2, 1, 2]

    provider3, quartz3, _s3, _els3, _fw3 = _setup()
    assert provider3.input_click("middle", 1, 400, 200) == (
        "Clicked at (400, 200) with the middle button.")
    events3 = quartz3.mouse_events()
    assert [event.event_type for event in events3[-2:]] == [25, 26]
    assert events3[-2].button == 2


def test_mouse_dispatcher_click_scroll_move_shapes():
    """The legacy mouse hand: move / click / double_click /
    right_click / scroll receipts match the fake backend's shapes."""
    provider, quartz, _s, _els, _fw = _setup()
    assert provider.input_mouse("move", x=400, y=200) == (
        "Moved mouse to (400, 200).")
    assert provider.input_mouse("click", x=400, y=200) == (
        "Clicked (click) at (400, 200).")
    assert provider.input_mouse("double_click", x=400, y=200) == (
        "Clicked (double_click) at (400, 200).")
    assert provider.input_mouse("right_click", x=400, y=200) == (
        "Clicked (right_click) at (400, 200).")
    right = [event for event in quartz.mouse_events()
             if event.event_type in (3, 4)]
    assert [event.event_type for event in right] == [3, 4]
    assert provider.input_mouse("scroll", x=400, y=200,
                                amount=-3) == (
        "Scrolled down by 3 at (400, 200).")
    handled, result = provider.input("mouse", "bogus")
    assert handled is True
    assert result.startswith("Unknown mouse action: 'bogus'")


def test_scroll_wheel_direction_and_axis():
    """Vertical scroll is one wheel (positive = up); horizontal
    scroll is two wheels (wheel1 = 0, wheel2 = the amount,
    positive = right). Zero is a no-op sentence."""
    provider, quartz, _s, _els, _fw = _setup()
    assert provider.input_scroll(3, 400, 200, False) == (
        "Scrolled up by 3 at (400, 200).")
    event = quartz.scroll_events()[0]
    assert (event.wheel_count, event.wheel1, event.wheel2) == (1, 3, None)
    assert provider.input_scroll(-2, 400, 200, True) == (
        "Scrolled left by 2 at (400, 200).")
    event = quartz.scroll_events()[1]
    assert (event.wheel_count, event.wheel1, event.wheel2) == (2, 0, -2)
    assert provider.input_scroll(0, 400, 200, False) == (
        "Scroll amount is 0 — nothing scrolled.")
    assert len(quartz.scroll_events()) == 2


def test_drag_holds_button_across_steps():
    """Drag: pre-glide to the start, button down, dragged steps,
    button up — the down precedes the first dragged event and
    the up follows the last."""
    provider, quartz, _s, _els, _fw = _setup()
    assert provider.input_drag(100, 100, 400, 200) == (
        "Dragged from (100, 100) to (400, 200).")
    events = quartz.mouse_events()
    kinds = [event.event_type for event in events]
    assert kinds.index(1) < kinds.index(6)  # down before dragged
    last_dragged = max(i for i, kind in enumerate(kinds)
                       if kind == 6)
    assert kinds.index(2) > last_dragged  # up after last dragged
    assert kinds.count(6) == 4
    assert kinds.count(1) == 1 and kinds.count(2) == 1


def test_drag_takeover_releases_button_and_reports_honestly():
    """A human grabs the mouse mid-drag (teleport after the 2nd
    dragged post): the drag aborts, the button is STILL released
    (the up is in a finally), and the receipt says where it
    stopped and that the button was released."""
    provider, quartz, _s, _els, _fw = _setup()
    # Posts: 4 pre-glide moves + down + dragged steps; teleport
    # after the 2nd dragged post (7th post overall).
    quartz.takeover_after = 7
    quartz.takeover_point = (250, 650)  # (500, 500) px at scale 2.0
    receipt = provider.input_drag(100, 100, 400, 200)
    assert receipt == ("Drag stopped at (500, 500) — the mouse moved "
                       "somewhere else mid-drag, so the drag was "
                       "aborted and the button released.")
    events = quartz.mouse_events()
    kinds = [event.event_type for event in events]
    assert kinds.count(6) == 2  # only 2 dragged steps landed
    assert kinds.count(1) == 1 and kinds.count(2) == 1
    up = [event for event in events if event.event_type == 2][0]
    assert up.point == (250.0, 650.0)


# ----------------------------------------------------------------------
# cursor_position — the pixel conversion at scale 2.0
# ----------------------------------------------------------------------

def test_cursor_position_pixel_conversion_at_scale_two():
    """Assumed conversion: Quartz point (100, 850) on a 900pt-high
    display at scale 2.0 → pixels (200, 100): x_px = x_pt × 2,
    y_px = (900 − y_pt) × 2 — flip-Y about the main display's top
    edge, scaled by the MAIN display's backing scale. Mixed-scale
    multi-display setups are approximated with that one scale;
    UNVERIFIED on a real Mac."""
    provider, quartz, _s, _els, _fw = _setup(
        cursor_points=(100, 850))
    handled, pos = provider.input("cursor_position")
    assert handled is True
    assert pos == (200, 100)


def test_cursor_position_unreadable_is_unhandled():
    """No CGEventCreate in Quartz → the position cannot be read →
    (False, None), so the mixin phrases its honest sentence."""
    quartz = _FakeQuartz()
    quartz.CGEventCreate = None
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=None,
        services=_FakeAppServices(trusted=True)))
    assert provider.input("cursor_position") == (False, None)


def test_input_unknown_method_is_unhandled():
    provider, _q, _s, _els, _fw = _setup()
    assert provider.input("bogus") == (False, None)


def test_input_frameworks_absent_is_unhandled():
    provider = MacNative(frameworks=types.SimpleNamespace(
        Quartz=None, AppKit=None, ApplicationServices=None))
    assert provider.input("type_text", "hi") == (False, None)
    assert provider.input("cursor_position") == (False, None)


def test_input_quartz_without_cgevent_api_is_unhandled():
    """A Quartz with no CGEvent input API at all (the 3a/3b/3c
    fakes, written when input was unwired) is not an input
    engine: the dispatcher reports the seam unavailable, so the
    caller phrases the honest unavailable sentence — not a
    failed-delivery receipt."""
    quartz = _FakeQuartz()
    for name in MacNative._INPUT_API_FUNCTIONS:
        setattr(quartz, name, None)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=None,
        services=_FakeAppServices(trusted=True)))
    assert provider.input("type_text", "hi") == (False, None)
    assert provider.input("press_hotkey", "cmd+c") == (False, None)
    assert provider.input("move", 400, 200) == (False, None)


# ----------------------------------------------------------------------
# Trust gate
# ----------------------------------------------------------------------

def test_untrusted_every_injecting_method_is_undeliverable():
    """AXIsProcessTrusted False → every injecting method returns
    handled=True with the undeliverable sentence (the Settings
    path included) and NOTHING posts — never a claimed delivery."""
    provider, quartz, _s, _els, _fw = _setup(trusted=False)
    results = [
        provider.input("type_text", "hi"),
        provider.input("press_hotkey", "cmd+c"),
        provider.input("mouse", "move", x=400, y=200, amount=3),
        provider.input("move", 400, 200),
        provider.input("click", "left", 1, 400, 200),
        provider.input("scroll", 3, 400, 200, False),
        provider.input("drag", 100, 100, 400, 200),
    ]
    for handled, receipt in results:
        assert handled is True
        assert "Input isn't available" in receipt
        assert "Accessibility permission is not granted" in receipt
        assert SETTINGS_PATH in receipt
    assert quartz.posted == []


def test_untrusted_cursor_position_still_reads():
    """Cursor position is a read, not an injection: it still
    works untrusted, like 3b's list/foreground reads."""
    provider, _q, _s, _els, _fw = _setup(
        trusted=False, cursor_points=(100, 850))
    assert provider.input("cursor_position") == (True, (200, 100))


def test_probe_unavailable_fails_closed():
    """No ApplicationServices at all → the trust probe cannot
    run → fail closed: the undeliverable sentence says the grant
    could not be verified, and nothing posts. Input never risks
    a silent drop (unlike the a11y seam, which proceeds on an
    unknown probe and lets the action's own result decide)."""
    quartz = _FakeQuartz()
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=None, services=None))
    handled, receipt = provider.input("type_text", "hi")
    assert handled is True
    assert "Input isn't available" in receipt
    assert "could not be verified" in receipt
    assert SETTINGS_PATH in receipt
    assert quartz.posted == []


# ----------------------------------------------------------------------
# set_value focus-and-type fallback (3c dependency)
# ----------------------------------------------------------------------

def test_set_value_fallback_focuses_selects_and_types():
    """The field does not support kAXValueAttribute, but it IS
    focusable: set_value focuses it (kAXFocusedAttribute), sends
    Cmd+A (select all, so the type REPLACES the old value), and
    types the payload through the input engine. The old value is
    untouched by AX — the type is what delivers it."""
    provider, quartz, services, elements, _fw = _setup(
        unsettable=("username",))
    _handled, root = provider.a11y("tree", "Start Page")
    username = _by_name(root, "Username")
    assert provider.a11y("set_value", username, "bob") == (True, None)
    assert ("set", "AXFocused", True) in services.calls
    assert elements["username"].attrs["AXValue"] == "aayur"
    keys = quartz.keyboard_events()
    # Cmd+A: cmd down, "a" (keycode 0) down/up, cmd up — then
    # "bob" as three Unicode down/up pairs.
    assert (keys[0].keycode, keys[0].down, keys[0].flags) == (
        55, True, 1 << 20)
    assert (keys[1].keycode, keys[1].unicode) == (0, None)
    assert [event.unicode for event in keys[4:]] == [
        "b", "b", "o", "o", "b", "b"]


def test_set_value_fallback_backend_receipt_never_echoes(monkeypatch):
    """End to end: the fallback types through the input engine and
    the mixin receipt reports the character count only — the typed
    text is never echoed."""
    backend, _p, quartz, services, elements = _backend_setup(
        monkeypatch, unsettable=("username",))
    receipt = backend.uia_type_text("Username", "bob")
    assert receipt == ("Typed 3 character(s) into 'Username' (Edit) "
                       "in the foreground window.")
    assert "bob" not in receipt
    assert ("set", "AXFocused", True) in services.calls
    assert [event.unicode for event in quartz.keyboard_events()
            if event.unicode] == ["b", "b", "o", "o", "b", "b"]


def test_set_value_fallback_unfocusable_refuses():
    """The field supports neither kAXValueAttribute nor focus:
    refuse honestly, and type nothing (no keyboard event posts)."""
    provider, quartz, services, elements, _fw = _setup(
        unsettable=("username",), unfocusable=("username",))
    _handled, root = provider.a11y("tree", "Start Page")
    username = _by_name(root, "Username")
    assert provider.a11y("set_value", username, "bob") == (False, None)
    assert quartz.keyboard_events() == []


def test_set_value_fallback_empty_payload_refuses():
    """An empty payload cannot replace a value by typing
    nothing: refuse rather than focus-and-type emptiness."""
    provider, quartz, _s, _els, _fw = _setup(
        unsettable=("username",))
    _handled, root = provider.a11y("tree", "Start Page")
    username = _by_name(root, "Username")
    assert provider.a11y("set_value", username, "") == (False, None)
    assert quartz.keyboard_events() == []


# ----------------------------------------------------------------------
# Microphone probe (Phase 2 owed, via AVFoundation)
# ----------------------------------------------------------------------

def _fake_avfoundation(status):
    """A fake AVFoundation module: the status enum value, and a
    requestAccess that fails the test if the probe ever prompts."""
    class _Device:
        calls = []

        @classmethod
        def authorizationStatusForMediaType_(cls, media_type):
            cls.calls.append(media_type)
            return status

        @classmethod
        def requestAccessForMediaType_(cls, media_type, handler=None):
            raise AssertionError(
                "the microphone probe must never prompt for access")

    return types.SimpleNamespace(
        AVMediaTypeAudio="soun", AVCaptureDevice=_Device)


def _mic_row(monkeypatch, status):
    """The microphone row of permission_inventory(darwin) with a
    fake AVFoundation returning ``status``."""
    fake = _fake_avfoundation(status)
    monkeypatch.setitem(sys.modules, "AVFoundation", fake)
    rows = permission_inventory(platform="darwin")
    row = next(item for item in rows if item["key"] == "microphone")
    return row, fake


def test_mic_probe_authorized_is_granted(monkeypatch):
    row, fake = _mic_row(monkeypatch, 3)
    assert row["state"] == "granted"
    assert fake.AVCaptureDevice.calls == ["soun"]


def test_mic_probe_denied_is_denied(monkeypatch):
    row, _fake = _mic_row(monkeypatch, 2)
    assert row["state"] == "denied"


def test_mic_probe_restricted_is_denied(monkeypatch):
    row, _fake = _mic_row(monkeypatch, 1)
    assert row["state"] == "denied"
    assert "restricted" in row["detail"]


def test_mic_probe_not_determined_is_unknown_not_yet_asked(monkeypatch):
    row, _fake = _mic_row(monkeypatch, 0)
    assert row["state"] == "unknown"
    assert "not yet asked" in row["detail"]


def test_mic_probe_absent_framework_keeps_existing_unknown(monkeypatch):
    """No AVFoundation module at all → the Phase 1 unknown and
    its exact reason, unchanged — never faked."""
    monkeypatch.delitem(sys.modules, "AVFoundation", raising=False)
    rows = permission_inventory(platform="darwin")
    row = next(item for item in rows if item["key"] == "microphone")
    assert row["state"] == "unknown"
    assert row["detail"] == (
        "unknown — no no-prompt probe exists via plain ctypes; the "
        "only public API is AVFoundation's "
        "authorizationStatusForMediaType, an Objective-C method that "
        "needs pyobjc (Phase 3); VYUK asks on first use instead")


def test_mic_probe_never_prompts(monkeypatch):
    """The fake's requestAccess raises if called: the inventory
    must never call it (the probe only READS the status)."""
    row, _fake = _mic_row(monkeypatch, 3)
    assert row["state"] == "granted"


def test_mic_probe_non_darwin_is_not_macos(monkeypatch):
    fake = _fake_avfoundation(3)
    monkeypatch.setitem(sys.modules, "AVFoundation", fake)
    rows = permission_inventory(platform="linux")
    row = next(item for item in rows if item["key"] == "microphone")
    assert row["state"] == "unknown"
    assert "not macOS" in row["detail"]
    assert fake.AVCaptureDevice.calls == []


# ----------------------------------------------------------------------
# Backend level — MacBackend._os_input wiring
# ----------------------------------------------------------------------

def test_backend_type_text_end_to_end(monkeypatch):
    backend, _p, quartz, _s, _els = _backend_setup(monkeypatch)
    receipt = backend.type_text("hi")
    assert receipt == ("Typed 2 character(s) into the focused app. "
                       "It went to: Start Page.")
    assert "hi" not in receipt
    assert len(quartz.keyboard_events()) == 4


def test_backend_press_hotkey_end_to_end(monkeypatch):
    backend, _p, quartz, _s, _els = _backend_setup(monkeypatch)
    assert backend.press_hotkey("cmd+c") == "Pressed hotkey: cmd+c"
    keys = quartz.keyboard_events()
    assert (keys[0].keycode, keys[0].flags) == (55, 1 << 20)
    assert (keys[-1].keycode, keys[-1].down) == (55, False)


def test_backend_move_cursor_end_to_end(monkeypatch):
    """move_cursor glides (provider defaults: 10 steps) and the
    receipt names the target."""
    backend, _p, quartz, _s, _els = _backend_setup(monkeypatch)
    assert backend.move_cursor(x=400, y=200) == (
        "Moved cursor to (400, 200).")
    assert quartz.cursor == (200.0, 800.0)


def test_backend_get_cursor_position(monkeypatch):
    backend, _p, _q, _s, _els = _backend_setup(
        monkeypatch, cursor_points=(100, 850))
    assert backend.get_cursor_position() == (
        "Cursor is at (200, 100) on a 2880x1800 screen.")


def test_backend_input_unavailable_without_frameworks():
    """No fakes anywhere: the honest Phase 2 sentence, and the
    lazy provider was never built."""
    backend = MacBackend()
    assert backend.type_text("hi") == backend._input_unavailable
    assert "Input isn't available" in backend.type_text("hi")
    assert backend._mac_native is None


def test_backend_untrusted_sentence_names_settings(monkeypatch):
    backend, _p, quartz, _s, _els = _backend_setup(
        monkeypatch, trusted=False)
    receipt = backend.type_text("hi")
    assert "Input isn't available" in receipt
    assert "Accessibility permission is not granted" in receipt
    assert SETTINGS_PATH in receipt
    assert quartz.posted == []


def test_backend_injected_input_seam_wins():
    """An injected input seam wins over the native provider — and
    the lazy provider is never even built."""
    backend = MacBackend(seams={
        "input": {"type_text": lambda text: "seam typed"}})
    assert backend.type_text("hi") == "seam typed"
    assert backend._mac_native is None


def test_backend_os_input_unknown_method_is_unhandled(monkeypatch):
    backend, _p, _q, _s, _els = _backend_setup(monkeypatch)
    assert backend._os_input("bogus") == (False, None)
