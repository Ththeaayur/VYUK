"""Mac catch-up M3 — desktop hands on Mac (tests/test_mac_catchup_m3.py).

Proves the M3 routing headless, on Linux, with faked Quartz and a
fake darwin backend — no real Mac exists (D-MAC-6), so a live Mac
run of the CGEvent posts, the ScreenCaptureKit loop rate, the
glide timing and the AX click edge stays UNVERIFIED; these tests
prove the SHAPE: hold/release post down-only/up-only pairs with
the right keycodes and accumulating modifier flags, the mixin
routes hold/release/cursor through the seams, control_input and
the drag tools route only when a darwin backend serves (Linux
keeps its Windows refusal), the reflex actuator and the input
ladder climb the Mac rungs, the platform capture loop serves
frames, the teach observer polls focus/click events and refuses
keystrokes honestly, and the Retina conversions scale exactly
once.

Hermetic by construction: the fake Quartz is a plain namespace
(no sys.modules patching); the fake darwin backend is a plain
object; get_backend is monkeypatched per test, never exported
globally (no VYUK_PLATFORM export — the M0 lesson). The real
Mac suites (test_mac_phase3_input etc.) are untouched.
"""

import sys
import threading
import time
import types

import pytest
from PIL import Image

from core.desktop import control_gesture as _gesture
from core.desktop import control_input as _control_input
from core.desktop import control_plus_files as _control_plus
from core.desktop import control_system as _control_system
from core.desktop import cursor_input as _cursor_input
from core.desktop import input_ladder as _ladder
from core.desktop import reflex_loop as _reflex
from core.desktop import screen_capture as _capture
from core.mini_orb_pointer import _default_list_windows
from core.platform._macos_native import (
    MacNative,
    pixels_point_to_quartz,
    points_to_pixels,
    quartz_rect_to_pixels,
)
from core.platform.macos import MacBackend
from core.skills_games import _default_find_window
from core.teach_observer import (
    OBSERVER_UNAVAILABLE_TEXT,
    MacInputObserver,
    TeachSession,
    _default_observer_factory,
)


# ----------------------------------------------------------------------
# Fake Quartz (minimal M3 shape) + fake frameworks
# ----------------------------------------------------------------------

class _FakeEvent:
    def __init__(self, kind, **fields):
        self.kind = kind
        self.flags = 0
        self.unicode = None
        self.__dict__.update(fields)


class _FakeQuartz:
    """Main-display geometry, the window list, the CGEvent
    keyboard/mouse API, a simulated cursor in Quartz points, and
    the HID button-state read. Posted events land in ``posted``."""

    def __init__(self, *, main_bounds=(0, 0, 1440, 900), scale=2.0,
                 windows=None, cursor_points=(720, 450),
                 button_states=None):
        self.main_bounds = main_bounds
        self.scale = scale
        self.windows = list(windows or [])
        self.cursor = tuple(cursor_points)
        self.posted = []
        self.fail_keycodes = set()
        self.button_states = dict(button_states or {})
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
        self.kCGMouseButtonLeft = 0
        self.kCGMouseButtonRight = 1
        self.kCGMouseButtonCenter = 2
        self.kCGScrollEventUnitLine = 0
        self.kCGEventFlagMaskShift = 1 << 17
        self.kCGEventFlagMaskControl = 1 << 18
        self.kCGEventFlagMaskAlternate = 1 << 19
        self.kCGEventFlagMaskCommand = 1 << 20
        self.kCGEventSourceStateHIDSystemState = 1
        self.CGPreflightScreenCaptureAccess = lambda: True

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

    def CGEventCreateKeyboardEvent(self, source, keycode, key_down):
        if int(keycode) in self.fail_keycodes:
            raise RuntimeError("fake key event refused")
        return _FakeEvent("keyboard", keycode=int(keycode),
                          down=bool(key_down))

    def CGEventKeyboardSetUnicodeString(self, event, length, string):
        event.unicode = string

    def CGEventSetFlags(self, event, flags):
        event.flags = int(flags)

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
                self.kCGEventLeftMouseDragged):
            self.cursor = event.point

    def CGEventSourceButtonState(self, state, button):
        return bool(self.button_states.get(int(button), False))

    def keyboard_events(self):
        return [event for _tap, event in self.posted
                if event.kind == "keyboard"]


def _window(number, title, pid=100, owner="Safari",
            bounds=(10, 20, 100, 50), layer=0, onscreen=True):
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


class _FakeAppServices:
    def __init__(self, *, trusted=True):
        self.trusted = trusted

    def AXIsProcessTrusted(self):
        return self.trusted


class _FakeRunningApp:
    def __init__(self, name, pid, *, active=False):
        self._name = name
        self._pid = pid
        self._active = active

    def localizedName(self):
        return self._name

    def bundleIdentifier(self):
        return f"com.example.{self._name.lower()}"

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
    def __init__(self, workspace):
        self._workspace = workspace

    def sharedWorkspace(self):
        return self._workspace


def _native_setup(*, trusted=True, quartz=None, windows=None):
    """A MacNative over the fakes. The fake cursor defaults to
    Quartz (720, 450) points — pixel (1440, 900) at scale 2.0."""
    if quartz is None:
        quartz = _FakeQuartz(windows=windows if windows is not None
                             else [_window(42, "Start Page")])
    services = _FakeAppServices(trusted=trusted)
    safari = _FakeRunningApp("Safari", 100, active=True)
    workspace = _FakeWorkspace([safari], frontmost=safari)
    appkit = types.SimpleNamespace(
        NSWorkspace=_WorkspaceHolder(workspace))
    frameworks = types.SimpleNamespace(
        Quartz=quartz, AppKit=appkit, ApplicationServices=services)
    provider = MacNative(frameworks=frameworks)
    provider._INPUT_GLIDE_STEPS = 4
    provider._INPUT_GLIDE_STEP_SLEEP = 0
    return provider, quartz, services


def _patch_frameworks(monkeypatch, frameworks):
    monkeypatch.setattr(
        MacNative, "_load_frameworks",
        lambda self: (frameworks, ""))


# ----------------------------------------------------------------------
# Fake darwin backend (records calls; real receipts)
# ----------------------------------------------------------------------

class _FakeDarwinBackend:
    """A darwin platform backend with the real receipt shapes.
    ``press_hotkey``/``hold_key``/``release_key``/``move``/``click``/
    ``scroll``/``drag`` record their calls; the window/capture/
    tree methods answer from canned data."""

    def __init__(self):
        self.name = "darwin"
        self.calls = []
        self.held = set()
        self.cursor = (100, 200)
        self.button_down = False
        self.titles = ["Start Page"]
        self.procs = ["Safari"]
        self._title_i = 0
        self._proc_i = 0
        self.windows = [(42, "Start Page"), (43, "Other")]
        self.window_rects = [(42, "Dino Game", 0, 0, 800, 600)]
        self.fg_rect = (10, 20, 110, 70)
        self.tree = {
            "name": "Start Page", "control_type": "Window",
            "rect": (10, 20, 110, 70),
            "children": [
                {"name": "Save", "control_type": "Button",
                 "rect": (20, 30, 60, 50), "children": []},
            ],
        }

    # -- input --
    def press_hotkey(self, keys):
        self.calls.append(("press_hotkey", keys))
        return "Pressed hotkey: %s" % keys

    def hold_key(self, keys):
        self.calls.append(("hold_key", keys))
        self.held.add(keys)
        return "Holding %s." % keys

    def release_key(self, keys):
        self.calls.append(("release_key", keys))
        was = keys in self.held
        self.held.discard(keys)
        if was:
            return "Released %s (was held by VYUK)." % keys
        return ("Released %s. It was not recorded as held by VYUK — "
                "a key-up was sent anyway as a rescue." % keys)

    def move_cursor(self, x=None, y=None, fx=None, fy=None,
                    relative=None, duration=0.6):
        self.calls.append(("move_cursor", x, y))
        self.cursor = (int(x), int(y))
        return "Moved cursor to (%s, %s)." % (x, y)

    def click_cursor(self, button="left", count=1, x=None, y=None,
                     fx=None, fy=None):
        self.calls.append(("click_cursor", button, count, x, y))
        if x is not None:
            self.cursor = (int(x), int(y))
        if count == 2:
            return "Double-clicked at (%s, %s) with the %s button." \
                % (x, y, button)
        return "Clicked at (%s, %s) with the %s button." \
            % (x, y, button)

    def scroll_cursor(self, amount, x=None, y=None, horizontal=False):
        self.calls.append(("scroll_cursor", amount, horizontal))
        direction = "up" if int(amount) > 0 else "down"
        return "Scrolled %s by %s at (%s, %s)." % (
            direction, abs(int(amount)), 0, 0)

    def drag_cursor(self, x1, y1, x2, y2, duration=0.8):
        self.calls.append(("drag_cursor", x1, y1, x2, y2))
        return "Dragged from (%s, %s) to (%s, %s)." % (x1, y1, x2, y2)

    def cursor_position(self):
        return tuple(self.cursor)

    def mouse_button_state(self, button="left"):
        return bool(self.button_down)

    def fence_point(self, x, y, bounds=None):
        return (int(x), int(y))

    def screen_size(self):
        return (2880, 1800)

    def virtual_bounds(self):
        return (0, 0, 2879, 1799)

    def list_displays(self):
        return [{"index": 1, "left": 0, "top": 0, "width": 4,
                 "height": 3, "primary": True}]

    def virtual_screen_bounds(self):
        return (0, 0, 4, 3)

    # -- windows --
    def foreground_title(self):
        title = self.titles[min(self._title_i, len(self.titles) - 1)]
        self._title_i += 1
        return title

    def foreground_process_name(self):
        proc = self.procs[min(self._proc_i, len(self.procs) - 1)]
        self._proc_i += 1
        return proc

    def enum_windows(self):
        return list(self.windows)

    def enum_window_rects(self):
        return list(self.window_rects)

    def foreground_window_rect(self):
        return tuple(self.fg_rect)

    # -- capture / a11y --
    def capture_native_image(self, full_screen=True):
        return (Image.new("RGB", (4, 3), "white"),
                {"backend": "platform"})

    def uia_tree_dict(self, window_title=""):
        return self.tree

    def describe_point(self, x, y):
        return '"Save" (Button) in Start Page'


def _patch_darwin(monkeypatch, backend=None):
    """get_backend() serves the fake darwin backend (and only
    here — no global VYUK_PLATFORM export). Returns the backend."""
    backend = backend if backend is not None else _FakeDarwinBackend()
    monkeypatch.setattr("core.platform.get_backend",
                        lambda: backend)
    return backend


# ----------------------------------------------------------------------
# MacNative hold / release
# ----------------------------------------------------------------------

class TestMacNativeHoldRelease:
    def test_hold_posts_down_only_with_keycode(self):
        provider, quartz, _s = _native_setup()
        assert provider.input_hold_key("w") == "Holding w."
        keys = quartz.keyboard_events()
        assert len(keys) == 1
        assert keys[0].keycode == 13  # kVK_ANSI_W
        assert keys[0].down is True
        assert provider._held_keys == {
            "w": {"kind": "keycode", "code": 13, "flags": 0}}

    def test_hold_combo_modifiers_first_flags_accumulate(self):
        provider, quartz, _s = _native_setup()
        assert provider.input_hold_key("ctrl+shift+a") == (
            "Holding ctrl+shift+a.")
        keys = quartz.keyboard_events()
        # ctrl down (flag 1<<18), shift down (both flags), a down.
        assert [(e.keycode, e.down) for e in keys] == [
            (59, True), (56, True), (0, True)]
        shift, ctrl, cmd, alt = 1 << 17, 1 << 18, 1 << 20, 1 << 19
        assert [e.flags for e in keys] == [ctrl, ctrl | shift,
                                           ctrl | shift]
        assert set(provider._held_keys) == {"ctrl", "shift", "a"}

    def test_release_posts_ups_in_reverse_order(self):
        provider, quartz, _s = _native_setup()
        provider.input_hold_key("ctrl+shift+a")
        quartz.posted.clear()
        assert provider.input_release_key("ctrl+shift+a") == (
            "Released ctrl+shift+a (was held by VYUK).")
        keys = quartz.keyboard_events()
        assert [(e.keycode, e.down) for e in keys] == [
            (0, False), (56, False), (59, False)]
        assert provider._held_keys == {}

    def test_release_of_unheld_key_is_a_named_rescue(self):
        provider, quartz, _s = _native_setup()
        assert provider.input_release_key("w") == (
            "Released w. It was not recorded as held by VYUK — "
            "a key-up was sent anyway as a rescue, which is a "
            "no-op when the key is already up.")
        keys = quartz.keyboard_events()
        assert len(keys) == 1 and keys[0].down is False

    def test_unknown_key_refused_by_name_nothing_held(self):
        provider, quartz, _s = _native_setup()
        receipt = provider.input_hold_key("boguskeyname")
        assert receipt.startswith("Unknown key: 'boguskeyname'")
        assert "nothing was held" in receipt
        assert quartz.posted == []
        assert provider._held_keys == {}

    def test_untrusted_system_gets_undeliverable_not_unknown_key(self):
        provider, quartz, _s = _native_setup(trusted=False)
        receipt = provider.input_hold_key("boguskeyname")
        assert "Accessibility permission is not granted" in receipt
        assert quartz.posted == []
        receipt = provider.input_hold_key("w")
        assert "Accessibility permission is not granted" in receipt
        assert quartz.posted == []

    def test_failed_hold_releases_partial_combo(self):
        provider, quartz, _s = _native_setup()
        quartz.fail_keycodes = {0}  # the "a" keycode fails
        receipt = provider.input_hold_key("ctrl+shift+a")
        assert receipt.startswith("Could not hold 'ctrl+shift+a'")
        assert "nothing is being held" in receipt
        assert provider._held_keys == {}
        # ctrl and shift went down, then came back up in reverse.
        keys = quartz.keyboard_events()
        assert [(e.keycode, e.down) for e in keys] == [
            (59, True), (56, True), (56, False), (59, False)]

    def test_failed_release_names_stuck_key_and_stays_recorded(self):
        provider, quartz, _s = _native_setup()
        provider.input_hold_key("w")
        quartz.fail_keycodes = {13}
        receipt = provider.input_release_key("w")
        assert receipt.startswith("Could not release w:")
        assert "may still be physically down" in receipt
        assert "w" in provider._held_keys  # retryable later
        quartz.fail_keycodes = set()
        assert provider.input_release_key("w") == (
            "Released w (was held by VYUK).")

    def test_mouse_button_state_reads_hid_state(self):
        provider, quartz, _s = _native_setup()
        quartz.button_states = {0: True, 1: False}
        assert provider.mouse_button_state("left") is True
        assert provider.mouse_button_state("right") is False
        assert provider.mouse_button_state("bogus") is None

    def test_mouse_button_state_missing_api_is_unknown(self):
        provider, quartz, _s = _native_setup()
        quartz.CGEventSourceButtonState = None
        assert provider.mouse_button_state("left") is None

    def test_hold_release_through_input_dispatcher(self):
        provider, quartz, _s = _native_setup()
        handled, receipt = provider.input("hold_key", "w")
        assert handled is True and receipt == "Holding w."
        handled, receipt = provider.input("release_key", "w")
        assert handled is True
        assert receipt == "Released w (was held by VYUK)."
        assert provider.input("bogus_method") == (False, None)


# ----------------------------------------------------------------------
# Mixin hold / release / cursor position (seam-injected backend)
# ----------------------------------------------------------------------

class TestMixinHoldReleaseCursor:
    def test_seam_hold_release_and_cursor_position(self):
        backend = MacBackend(seams={
            "input": {
                "hold_key": lambda keys: "Holding %s." % keys,
                "release_key": lambda keys:
                    "Released %s (was held by VYUK)." % keys,
                "cursor_position": lambda: (1440, 900),
                "mouse_button_state": lambda button: True,
            }})
        assert backend.hold_key("w") == "Holding w."
        assert backend.release_key("w") == (
            "Released w (was held by VYUK).")
        assert backend.cursor_position() == (1440, 900)
        assert backend.mouse_button_state("left") is True

    def test_mixin_cursor_position_unhandled_is_none(self):
        backend = MacBackend(seams={})
        assert backend.cursor_position() is None
        assert backend.mouse_button_state("left") is None

    def test_native_cursor_position_reads_fake_quartz(self):
        provider, quartz, _s = _native_setup()
        # Quartz (720, 450) points at scale 2.0, main 1440x900
        # points -> pixel (1440, 900): one scaling, flipped Y.
        assert provider.input_cursor_position() == (True, (1440, 900))

# ----------------------------------------------------------------------
# control_input hold / release routing (darwin-gated)
# ----------------------------------------------------------------------

class TestControlInputMacRouting:
    def _patch_control(self, monkeypatch, backend):
        monkeypatch.setattr(_control_input, "_routed_backend",
                            lambda: backend)
        monkeypatch.setattr(_control_input, "_input_blocked",
                            lambda: None)
        monkeypatch.setattr(_control_input, "_expectation_refusal",
                            lambda: None)
        _control_input._HELD_KEYS.clear()

    def test_timed_hold_routes_and_releases(self, monkeypatch):
        backend = _FakeDarwinBackend()
        self._patch_control(monkeypatch, backend)
        msg = _control_input.hold_key("w", 0.2)
        assert "Held w for 0.2 s" in str(msg)
        assert backend.calls == [("hold_key", "w"),
                                 ("release_key", "w")]
        assert backend.held == set()

    def test_cross_call_hold_then_release(self, monkeypatch):
        backend = _FakeDarwinBackend()
        self._patch_control(monkeypatch, backend)
        msg = _control_input.hold_key("w")
        assert "Holding w" in str(msg)
        # The trip does NOT release a cross-call Mac hold — the
        # receipt says the watchdog cap is the rescue.
        assert "watchdog cap is the rescue" in str(msg)
        assert ("key", "w") in _control_input._HELD_KEYS
        released = _control_input.release_key("w")
        assert "was held by VYUK" in released
        assert ("key", "w") not in _control_input._HELD_KEYS
        assert backend.held == set()

    def test_watchdog_auto_releases_abandoned_mac_hold(
            self, monkeypatch):
        backend = _FakeDarwinBackend()
        self._patch_control(monkeypatch, backend)
        monkeypatch.setattr(_control_input, "MAX_HOLD_S", 0.3)
        _control_input.hold_key("w")
        assert ("key", "w") in _control_input._HELD_KEYS
        time.sleep(0.8)
        assert ("key", "w") not in _control_input._HELD_KEYS
        assert ("release_key", "w") in backend.calls
        assert backend.held == set()

    def test_scancode_mode_routes_on_mac_no_scan_code_refusal(
            self, monkeypatch):
        backend = _FakeDarwinBackend()
        self._patch_control(monkeypatch, backend)
        msg = _control_input.hold_key("w", 0.1, mode="scancode")
        assert "Held w for 0.1 s" in str(msg)
        assert ("hold_key", "w") in backend.calls

    def test_non_darwin_backend_keeps_windows_refusal(
            self, monkeypatch):
        linux = _FakeDarwinBackend()
        linux.name = "linux"
        self._patch_control(monkeypatch, linux)
        assert "Key hold unavailable" in _control_input.hold_key("w")
        assert "Key release unavailable" in \
            _control_input.release_key("w")
        assert linux.calls == []  # never routed

    def test_trip_mid_timed_hold_releases_early(self, monkeypatch):
        backend = _FakeDarwinBackend()
        self._patch_control(monkeypatch, backend)
        calls = {"n": 0}

        def _blocked():
            calls["n"] += 1
            return None if calls["n"] == 1 else "failsafe tripped"

        monkeypatch.setattr(_control_input, "_input_blocked",
                            _blocked)
        msg = _control_input.hold_key("w", 5)
        assert "failsafe tripped" in str(msg)
        assert ("release_key", "w") in backend.calls


# ----------------------------------------------------------------------
# drag_mouse / modifier_drag routing (darwin-gated)
# ----------------------------------------------------------------------

class TestDragMacRouting:
    def _patch_drag(self, monkeypatch, backend):
        monkeypatch.setattr("core.desktop.control_base._routed_backend",
                            lambda: backend)
        monkeypatch.setattr("core.desktop.cursor_geometry._routed_backend",
                            lambda: backend)
        monkeypatch.setattr(_control_plus, "_input_blocked",
                            lambda: None)

    def test_drag_mouse_routes_through_backend(self, monkeypatch):
        backend = _FakeDarwinBackend()
        self._patch_drag(monkeypatch, backend)
        result = _control_plus.drag_mouse(10, 10, 20, 20)
        assert "Dragged from (10, 10) to (20, 20)." in str(result)
        assert ("drag_cursor", 10, 10, 20, 20) in backend.calls

    def test_modifier_drag_holds_across_the_drag(self, monkeypatch):
        backend = _FakeDarwinBackend()
        self._patch_drag(monkeypatch, backend)
        result = _control_plus.modifier_drag("shift", 10, 10, 20, 20)
        assert "with shift held during the drag" in str(result)
        kinds = [c[0] for c in backend.calls]
        assert kinds == ["hold_key", "drag_cursor", "release_key"]

    def test_drag_failure_still_releases_the_modifier(
            self, monkeypatch):
        backend = _FakeDarwinBackend()

        def _failing_drag(*args, **kwargs):
            raise RuntimeError("no display")

        backend.drag_cursor = _failing_drag
        self._patch_drag(monkeypatch, backend)
        result = _control_plus.modifier_drag("shift", 10, 10, 20, 20)
        assert "Could not drag the mouse" in str(result)
        assert ("release_key", "shift") in backend.calls

    def test_non_darwin_backend_keeps_windows_refusal(
            self, monkeypatch):
        linux = _FakeDarwinBackend()
        linux.name = "linux"
        self._patch_drag(monkeypatch, linux)
        monkeypatch.setattr(_control_plus, "_is_windows",
                            lambda: False)
        assert "Modifier drag unavailable" in \
            _control_plus.modifier_drag("shift", 0, 0, 1, 1)
        assert linux.calls == []


# ----------------------------------------------------------------------
# Cursor position + foreground identity (darwin branches)
# ----------------------------------------------------------------------

class TestCursorAndForeground:
    def test_read_cursor_position_via_darwin_backend(
            self, monkeypatch):
        backend = _FakeDarwinBackend()
        backend.cursor = (321, 654)
        monkeypatch.setattr(_cursor_input, "_darwin_backend",
                            lambda: backend)
        assert _cursor_input._read_cursor_position() == (321, 654)

    def test_read_cursor_position_none_without_backend(
            self, monkeypatch):
        monkeypatch.setattr(_cursor_input, "_darwin_backend",
                            lambda: None)
        monkeypatch.setattr(_cursor_input, "_is_windows",
                            lambda: False)
        assert _cursor_input._read_cursor_position() is None

    def test_foreground_title_via_darwin_backend(self, monkeypatch):
        backend = _FakeDarwinBackend()
        monkeypatch.setattr(_gesture, "_routed_backend",
                            lambda: backend)
        monkeypatch.setattr(_gesture, "_is_windows", lambda: False)
        assert _gesture._foreground_title() == "Start Page"

    def test_foreground_title_none_without_backend(self, monkeypatch):
        monkeypatch.setattr(_gesture, "_routed_backend",
                            lambda: None)
        monkeypatch.setattr(_gesture, "_is_windows", lambda: False)
        assert _gesture._foreground_title() is None

    def test_foreground_identity_mac_shape(self, monkeypatch):
        backend = _FakeDarwinBackend()
        _patch_darwin(monkeypatch, backend)
        monkeypatch.setattr(_gesture, "_routed_backend",
                            lambda: backend)
        monkeypatch.setattr(_gesture, "_is_windows", lambda: False)
        identity = _gesture._foreground_identity()
        assert identity["title"] == "Start Page"
        assert identity["hwnd"] == 42  # exact-title match in the list
        assert identity["proc"] == "Safari"
        # The Mac window list carries no owner pid — None, never
        # a guessed one.
        assert identity["pid"] is None

    def test_foreground_identity_no_exact_match_no_hwnd(
            self, monkeypatch):
        backend = _FakeDarwinBackend()
        backend.titles = ["No Such Window"]
        _patch_darwin(monkeypatch, backend)
        monkeypatch.setattr(_gesture, "_routed_backend",
                            lambda: backend)
        monkeypatch.setattr(_gesture, "_is_windows", lambda: False)
        identity = _gesture._foreground_identity()
        assert identity["title"] == "No Such Window"
        assert identity["hwnd"] is None


# ----------------------------------------------------------------------
# diagnose_input_blocked: darwin vs Linux
# ----------------------------------------------------------------------

class TestDiagnoseInputBlocked:
    def test_darwin_has_no_uipi_wall(self, monkeypatch):
        _patch_darwin(monkeypatch)
        got = _control_system.diagnose_input_blocked(1234)
        assert got["blocked"] is False
        assert got["checked"] is True
        assert "no UIPI" in got["reason"]
        assert "Accessibility trust check" in got["reason"]

    def test_linux_still_fails_closed(self):
        # No patch: this host's backend is Linux, so the
        # pre-existing fail-closed refusal stands.
        got = _control_system.diagnose_input_blocked(1234)
        assert got["blocked"] is True
        assert got["checked"] is False
        assert "not Windows" in got["reason"]


# ----------------------------------------------------------------------
# Game find_window + mini-orb list_windows (darwin branches)
# ----------------------------------------------------------------------

class TestFindWindowAndOrbList:
    def test_find_window_via_backend_rects(self, monkeypatch):
        _patch_darwin(monkeypatch)
        got = _default_find_window(
            {"window_title_match": "dino",
             "display_name": "Dino"})
        assert got["ok"] is True
        assert got["rect"] == (0, 0, 800, 600)
        assert got["title"] == "Dino Game"
        assert got["pid"] is None  # no owner pid in the Mac list

    def test_find_window_multiple_matches_refuses(self, monkeypatch):
        backend = _FakeDarwinBackend()
        backend.window_rects = [
            (42, "Dino Game", 0, 0, 800, 600),
            (43, "Dino Game 2", 0, 0, 800, 600),
        ]
        _patch_darwin(monkeypatch, backend)
        got = _default_find_window(
            {"window_title_match": "dino",
             "display_name": "Dino"})
        assert got["ok"] is False
        assert "more than one window matches" in got["reason"]

    def test_find_window_not_open_refuses(self, monkeypatch):
        _patch_darwin(monkeypatch)
        got = _default_find_window(
            {"window_title_match": "sekiro",
             "display_name": "Sekiro"})
        assert got["ok"] is False
        assert "game window is not open" in got["reason"]

    def test_orb_list_windows_via_backend_rects(self, monkeypatch):
        _patch_darwin(monkeypatch)
        listed = _default_list_windows()
        assert listed["ok"] is True
        window = listed["windows"][0]
        assert window == {"handle": 42, "title": "Dino Game",
                          "left": 0, "top": 0, "width": 800,
                          "height": 600}

# ----------------------------------------------------------------------
# _PlatformBackend capture loop
# ----------------------------------------------------------------------

class TestPlatformBackendLoop:
    def test_loop_serves_frames_and_stops(self):
        fake = _FakeDarwinBackend()
        backend = _capture._PlatformBackend(backend=fake)
        assert backend.backend_name == "platform"
        assert backend.is_loop_running() is False
        backend.start_loop(1, (0, 0, 4, 3), 30)
        try:
            assert backend.is_loop_running() is True
            frame = None
            for _ in range(50):
                frame = backend.latest_loop_frame()
                if frame is not None:
                    break
                time.sleep(0.01)
            assert frame is not None
            arr, _ts = frame
            assert arr.shape == (3, 4, 3)
        finally:
            backend.stop_loop()
        assert backend.is_loop_running() is False

    def test_start_capture_latest_frame_through_module(self):
        fake = _FakeDarwinBackend()
        backend = _capture._PlatformBackend(backend=fake)
        started = _capture.start_capture(
            monitor=1, region=(0, 0, 4, 3), target_fps=30,
            backend=backend)
        assert started["ok"] is True, started
        try:
            got = None
            for _ in range(50):
                got = _capture.latest_frame(backend=backend)
                if got.get("ok"):
                    break
                time.sleep(0.01)
            assert got["ok"] is True
            assert got["backend"] == "platform"
            assert got["frame"].shape == (3, 4, 3)
        finally:
            _capture.stop_capture(backend=backend)


# ----------------------------------------------------------------------
# BackendActuator + default_actuator
# ----------------------------------------------------------------------

class TestBackendActuator:
    def test_actuator_dispatches_through_darwin_backend(
            self, monkeypatch):
        backend = _FakeDarwinBackend()
        _patch_darwin(monkeypatch, backend)
        act = _reflex.BackendActuator()
        assert act.press("space") is True
        assert act.click(10, 20) is True
        assert act.move(30, 40) is True
        assert act.scroll(dy=3) is True
        assert act.hold_down("w") is True
        assert act.release("w") is True
        kinds = [c[0] for c in backend.calls]
        assert kinds == ["press_hotkey", "click_cursor",
                         "move_cursor", "scroll_cursor",
                         "hold_key", "release_key"]

    def test_actuator_false_without_darwin_backend(self, monkeypatch):
        monkeypatch.setattr("core.platform.get_backend",
                            lambda: _FakeDarwinBackend())
        # The fake above IS darwin; prove the negative with a
        # Linux-named backend instead.
        linux = _FakeDarwinBackend()
        linux.name = "linux"
        monkeypatch.setattr("core.platform.get_backend",
                            lambda: linux)
        act = _reflex.BackendActuator()
        assert act.press("space") is False
        assert act.click(10, 20) is False
        assert act.move(30, 40) is False
        assert act.scroll(dy=3) is False
        assert act.hold_down("w") is False
        assert act.release("w") is False
        assert linux.calls == []

    def test_default_actuator_selection(self, monkeypatch):
        _patch_darwin(monkeypatch)
        assert isinstance(_reflex.default_actuator(),
                          _reflex.BackendActuator)
        linux = _FakeDarwinBackend()
        linux.name = "linux"
        monkeypatch.setattr("core.platform.get_backend",
                            lambda: linux)
        assert isinstance(_reflex.default_actuator(),
                          _reflex.HubActuator)


# ----------------------------------------------------------------------
# ReflexSession degraded for the platform backend
# ----------------------------------------------------------------------

def _platform_frame_source():
    """capture_fns whose latest frame is a platform-backend frame."""
    import numpy as np

    frame = np.zeros((3, 4, 3), dtype="uint8")

    def _start(**kwargs):
        return {"ok": True}

    def _latest():
        return {"ok": True, "backend": "platform", "frame": frame,
                "timestamp": time.monotonic()}

    def _stop():
        return {"ok": True}

    return (_start, _latest, _stop)


def _dxcam_frame_source():
    import numpy as np

    frame = np.zeros((3, 4, 3), dtype="uint8")

    def _start(**kwargs):
        return {"ok": True}

    def _latest():
        return {"ok": True, "backend": "dxcam", "frame": frame,
                "timestamp": time.monotonic()}

    def _stop():
        return {"ok": True}

    return (_start, _latest, _stop)


class TestReflexSessionDegraded:
    def _session(self, capture_fns):
        ruleset = _reflex.dino_rule_set(
            [0, 0, 4, 3], strip=[0, 0, 4, 1],
            dino_rect=[1, 1, 2, 2])
        return _reflex.ReflexSession(
            ruleset, app="chrome", monitor=1, target_fps=60,
            title="Dino", actuator=_reflex.NullActuator(),
            capture_fns=capture_fns, guard=lambda: None,
            preflight=lambda *a, **k: (None, []))

    def test_platform_capture_is_degraded(self):
        session = self._session(_platform_frame_source())
        started = session.start()
        assert started["ok"] is True, started
        assert started["degraded"] is True
        session.end()

    def test_dxcam_capture_is_not_degraded(self):
        session = self._session(_dxcam_frame_source())
        started = session.start()
        assert started["ok"] is True, started
        assert started["degraded"] is False
        session.end()


# ----------------------------------------------------------------------
# input_attempt on darwin (Mac rungs)
# ----------------------------------------------------------------------

class TestInputAttemptMac:
    def _patch_attempt(self, monkeypatch, backend, tmp_path):
        _patch_darwin(monkeypatch, backend)
        monkeypatch.setattr(_control_input, "_routed_backend",
                            lambda: backend)
        monkeypatch.setattr(_control_input, "_input_blocked",
                            lambda: None)
        monkeypatch.setattr(_control_input, "_expectation_refusal",
                            lambda: None)
        monkeypatch.setattr("core.desktop.control_base._routed_backend",
                            lambda: backend)
        monkeypatch.setattr(_control_plus, "_input_blocked",
                            lambda: None)
        monkeypatch.setattr(_ladder, "preflight",
                            lambda *a, **k: (None, []))
        # No screen image on this host: the verify step has no
        # channel, so a delivered input reads as unverified
        # (never as a silent drop to climb from).
        monkeypatch.setattr(
            _ladder.ProductionExecutor, "_screen_image",
            staticmethod(lambda: None))
        monkeypatch.setattr(_ladder, "_default_memory_path",
                            lambda: tmp_path / "input_rungs.json")
        monkeypatch.setattr(
            "core.desktop.uia_discover._routed_backend",
            lambda: backend)

    def test_hotkey_attempt_names_cgevent_rung(
            self, monkeypatch, tmp_path):
        backend = _FakeDarwinBackend()
        self._patch_attempt(monkeypatch, backend, tmp_path)
        msg = _ladder.input_attempt("hotkey", keys="enter")
        # No verification channel on this host (no snapshot, no
        # screen image): the input was sent, nothing can say
        # whether it landed — unverified, never claimed done,
        # and the rung named is CGEventPost.
        assert "CGEventPost" in str(msg)
        assert "not confirmed" in str(msg)
        assert ("press_hotkey", "enter") in backend.calls

    def test_click_attempt_names_a11y_then_cgevent(
            self, monkeypatch, tmp_path):
        backend = _FakeDarwinBackend()
        self._patch_attempt(monkeypatch, backend, tmp_path)
        # No control name: the a11y rung cannot deliver, so the
        # ladder stops at delivery failure — it does not climb
        # to a rung for an input that never left the machine.
        msg = _ladder.input_attempt("click", x=10, y=20)
        assert "AXUIElement pattern" in str(msg)
        assert "delivery failed" in str(msg)

    def test_linux_still_refuses(self, monkeypatch, tmp_path):
        linux = _FakeDarwinBackend()
        linux.name = "linux"
        monkeypatch.setattr("core.platform.get_backend",
                            lambda: linux)
        monkeypatch.setattr(_ladder, "_default_memory_path",
                            lambda: tmp_path / "input_rungs.json")
        msg = _ladder.input_attempt("hotkey", keys="enter")
        assert "Windows-only" in msg
        assert linux.calls == []

    def test_mac_rung_memory_validates_mac_rungs(self, tmp_path):
        memory = _ladder.RungMemory(path=tmp_path / "rungs.json")
        memory.record("safari", "hotkey", "cgevent", True)
        assert memory.remembered("safari", "hotkey") == "cgevent"
        memory.record("safari", "click", "a11y", True)
        assert memory.remembered("safari", "click") == "a11y"
        order = _ladder.plan_attempt_order(
            "hotkey", remembered="cgevent",
            rungs=_ladder.MAC_RUNGS_FOR_ACTION["hotkey"])
        assert order[0] == "cgevent"


# ----------------------------------------------------------------------
# perception_adapter.observe with a faked darwin backend
# ----------------------------------------------------------------------

class TestObserveMac:
    def test_observe_foreground_identity_and_marks(
            self, monkeypatch):
        from core.desktop import perception_adapter as _pa

        backend = _FakeDarwinBackend()
        _patch_darwin(monkeypatch, backend)
        # control_gesture holds its own _routed_backend binding
        # (imported from control_base) — patch it, not the base.
        monkeypatch.setattr("core.desktop.control_gesture._routed_backend",
                            lambda: backend)
        monkeypatch.setattr("core.desktop.uia_discover._routed_backend",
                            lambda: backend)
        monkeypatch.setattr("core.desktop.uia_marks._routed_backend",
                            lambda: backend)
        monkeypatch.setattr("core.desktop.vision_capture._routed_backend",
                            lambda: backend)
        snap = _pa.observe()
        fg = snap.get("foreground_identity") or {}
        assert fg.get("title") == "Start Page"
        assert fg.get("proc") == "Safari"
        # The AX tree served marks through the backend.
        marks = snap.get("marks") or []
        assert any(m.get("name") == "Save" for m in marks)


# ----------------------------------------------------------------------
# MacInputObserver (poll-based, no tap)
# ----------------------------------------------------------------------

class TestMacInputObserver:
    def test_linux_start_refuses_honestly(self):
        seen = []
        observer = MacInputObserver(seen.append)
        assert observer.start() == OBSERVER_UNAVAILABLE_TEXT
        assert observer.running is False

    def test_focus_and_click_events(self, monkeypatch):
        backend = _FakeDarwinBackend()
        backend.titles = ["A", "A", "B", "B"]
        backend.procs = ["Safari", "Safari", "Safari", "Safari"]
        backend.cursor = (100, 200)
        seen = []
        states = iter([False, True, True, False])

        def _button(_name="left"):
            try:
                return next(states)
            except StopIteration:
                return False

        backend.mouse_button_state = _button
        monkeypatch.setattr(sys, "platform", "darwin")
        observer = MacInputObserver(
            seen.append,
            control_resolver=lambda x, y, t: ("Save", "Button", False),
            backend=backend, poll_s=0.02)
        assert observer.start() == ""
        try:
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                kinds = [e.kind for e in seen]
                if "focus" in kinds and "click" in kinds:
                    break
                time.sleep(0.01)
        finally:
            observer.stop()
        assert observer.running is False
        focus = [e for e in seen if e.kind == "focus"]
        assert focus and focus[0].window_title == "B"
        clicks = [e for e in seen if e.kind == "click"]
        assert len(clicks) == 1  # one rising edge, not one per poll
        assert (clicks[0].x, clicks[0].y) == (100, 200)
        assert clicks[0].control_name == "Save"
        assert clicks[0].control_type == "Button"

    def test_launch_event_on_process_change(self, monkeypatch):
        backend = _FakeDarwinBackend()
        backend.titles = ["A", "B"]
        backend.procs = ["Safari", "Chrome"]
        backend.mouse_button_state = lambda _n="left": False
        seen = []
        monkeypatch.setattr(sys, "platform", "darwin")
        observer = MacInputObserver(seen.append, backend=backend,
                                    poll_s=0.02)
        assert observer.start() == ""
        try:
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline and not seen:
                time.sleep(0.01)
        finally:
            observer.stop()
        assert seen and seen[0].kind == "launch"
        assert seen[0].app_name == "Chrome"

    def test_factory_picks_mac_observer_on_darwin(self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "darwin")
        assert _default_observer_factory() is MacInputObserver
        session = TeachSession("routine")
        assert session._observer_factory is MacInputObserver

    def test_factory_picks_windows_observer_elsewhere(
            self, monkeypatch):
        monkeypatch.setattr(sys, "platform", "linux")
        from core.teach_observer import WindowsInputObserver

        assert _default_observer_factory() is WindowsInputObserver
        session = TeachSession("routine")
        assert session._observer_factory is WindowsInputObserver


# ----------------------------------------------------------------------
# Retina geometry: scale exactly once
# ----------------------------------------------------------------------

class TestRetinaGeometry:
    def test_points_to_pixels_scales_once(self):
        assert points_to_pixels(720, 2.0) == 1440
        assert points_to_pixels(450, 2.0) == 900

    def test_quartz_rect_round_trip_scales_once(self):
        # A Quartz rect (points, bottom-left origin) on a 1440x900
        # point main display at scale 2.0 -> true pixels,
        # top-left origin — and back again. The bottom-left
        # Quartz point (10, 20) is pixel (20, 1760).
        rect = quartz_rect_to_pixels((10, 20, 100, 50), 900, 2.0)
        assert rect == (20, 1660, 220, 1760)
        back = pixels_point_to_quartz(20, 1760, 900, 2.0)
        assert back == (10.0, 20.0)

    def test_norm1000_to_pixels_uses_pixel_size_not_points(self):
        # The click ladder's norm-1000 fractions are fractions of
        # the PIXEL screen (2880x1800 at scale 2.0), not of the
        # 1440x900 point screen — a 0.5 fraction is pixel 1440,
        # never 720 (which would be a double scale).
        backend = MacBackend(seams={
            "screenshot": {"screen_size": lambda: (2880, 1800)}})
        w, h = backend.screen_size()
        assert (w, h) == (2880, 1800)
        assert backend.norm1000_to_pixels(500, 500, w, h) == (1440, 900)
