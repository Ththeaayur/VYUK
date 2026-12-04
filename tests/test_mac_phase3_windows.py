"""Mac Phase 3b — windows (tests/test_mac_phase3_windows.py).

Covers what Phase 3b wired, headless, on Linux with faked pyobjc
frameworks injected into ``MacNative`` — no real Mac exists
(D-MAC-6), so a live Mac run of the NSWorkspace/AXUIElement calls,
the trust probe and the Retina conversion stays UNVERIFIED; these
tests prove the seam's SHAPE: the right filtering and order, the
AX calls each action makes, the honest receipts, and the trust gate.

Hermetic by construction: the fake frameworks are plain namespaces
(no ``sys.modules`` patching of real modules, no filesystem, no
network); the backend-level tests monkeypatch
``MacNative._load_frameworks`` so ``MacBackend``'s lazy provider
sees the fakes, the way the Phase 3a tests do. Phase 1/2/3a test
files are untouched.
"""

import types

from PIL import Image

from core.macos_permissions import accessibility_denied_hint
from core.platform._macos_native import MacNative
from core.platform.macos import MacBackend


# ----------------------------------------------------------------------
# Fake pyobjc frameworks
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


class _FakeQuartz:
    """A fake Quartz module: the calls ``MacNative`` makes, with a
    mutable window list so a close press / a dying window can be
    observed through a fresh list read."""

    def __init__(self, *, main_bounds=(0, 0, 1440, 900), scale=2.0,
                 windows=None):
        self.main_bounds = main_bounds
        self.scale = scale
        self.windows = list(windows or [])
        self.kCGWindowListOptionOnScreenOnly = 1
        self.kCGNullWindowID = 0
        self.kCGWindowImageDefault = 0
        self.CGRectInfinite = ("INFINITE",)
        self.CGPreflightScreenCaptureAccess = lambda: True
        self.create_image_calls = []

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

    def CGRectMake(self, x, y, w, h):
        return (x, y, w, h)

    # -- minimal grab support (pins the 3b re-point decision only) --

    def CGWindowListCreateImage(self, rect, option, window_id,
                                image_option):
        self.create_image_calls.append((rect, option, window_id))
        if rect == self.CGRectInfinite:
            w = int(round(self.main_bounds[2] * self.scale))
            h = int(round(self.main_bounds[3] * self.scale))
        else:
            _x, _y, w, h = rect
            w = int(round(w * self.scale))
            h = int(round(h * self.scale))
        return _FakeCGImage(w, h)

    def CGImageGetWidth(self, image):
        return image.width

    def CGImageGetHeight(self, image):
        return image.height

    def CGImageGetBitsPerPixel(self, image):
        return 32

    def CGImageGetBytesPerRow(self, image):
        return image.width * 4

    def CGImageGetBitmapInfo(self, image):
        return 0x2002

    def CGImageGetDataProvider(self, image):
        return image

    def CGDataProviderCopyData(self, provider):
        return bytes(provider.width * provider.height * 4)


class _FakeCGImage:
    def __init__(self, width, height):
        self.width = width
        self.height = height


class _FakeAXElement:
    """A stand-in AXUIElement: attributes are a plain dict."""

    def __init__(self, attrs=None):
        self.attrs = dict(attrs or {})


class _FakeAppServices:
    """A fake ApplicationServices: AX attribute reads/writes/
    actions over _FakeAXElement dicts, the trust probe, and the
    AX constants as their real CFString values. ``on_press`` is
    an optional hook called when an AXPress action is performed
    (a test wires it to remove a window from the Quartz list)."""

    def __init__(self, *, trusted=True, app_elements=None,
                 on_press=None):
        self.trusted = trusted
        self.app_elements = dict(app_elements or {})
        self.on_press = on_press
        self.calls = []
        self.kAXFocusedWindowAttribute = "AXFocusedWindow"
        self.kAXWindowsAttribute = "AXWindows"
        self.kAXTitleAttribute = "AXTitle"
        self.kAXPositionAttribute = "AXPosition"
        self.kAXSizeAttribute = "AXSize"
        self.kAXMinimizedAttribute = "AXMinimized"
        self.kAXCloseButtonAttribute = "AXCloseButton"
        self.kAXRaiseAction = "AXRaise"
        self.kAXPressAction = "AXPress"

    def AXIsProcessTrusted(self):
        return self.trusted

    def AXUIElementCreateApplication(self, pid):
        return self.app_elements.get(int(pid))

    def AXUIElementCopyAttributeValue(self, element, attr):
        self.calls.append(("copy", attr))
        if element is None:
            return (1, None)
        if attr not in element.attrs:
            return (2, None)  # kAXErrorNoValue
        return (0, element.attrs[attr])

    def AXUIElementSetAttributeValue(self, element, attr, value):
        self.calls.append(("set", attr, value))
        element.attrs[attr] = value
        return 0

    def AXUIElementPerformAction(self, element, action):
        self.calls.append(("perform", action))
        if action == "AXPress" and self.on_press is not None:
            self.on_press(element, action)
        return 0


class _FakeRunningApp:
    """A stand-in NSRunningApplication."""

    def __init__(self, name, pid, *, active=False, bundle=None):
        self._name = name
        self._pid = pid
        self._active = active
        self.bundle = bundle or f"com.example.{name.lower()}"
        self.workspace = None
        self.calls = []

    def localizedName(self):
        return self._name

    def bundleIdentifier(self):
        return self.bundle

    def processIdentifier(self):
        return self._pid

    def isActive(self):
        return self._active

    def terminate(self):
        self.calls.append("terminate")
        if self.workspace is not None:
            self.workspace.remove_app(self)
        return True

    def activateWithOptions_(self, options):
        self.calls.append(("activate", options))
        if self.workspace is not None:
            self.workspace.set_frontmost(self)
        return True


class _StubbornApp(_FakeRunningApp):
    """An app whose terminate() reports failure and stays running."""

    def terminate(self):
        self.calls.append("terminate")
        return False


class _FakeWorkspace:
    def __init__(self, apps, frontmost=None):
        self.apps = list(apps)
        self._frontmost = frontmost
        for app in self.apps:
            app.workspace = self

    def frontmostApplication(self):
        return self._frontmost

    def runningApplications(self):
        return list(self.apps)

    def set_frontmost(self, app):
        self._frontmost = app

    def remove_app(self, app):
        if app in self.apps:
            self.apps.remove(app)
        if self._frontmost is app:
            self._frontmost = None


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


def _ax_window(title, pos=(10, 20), size=(100, 50), *,
               minimized=False, close_button=True):
    """An AX window element; its close button is a child element
    when ``close_button`` is set."""
    element = _FakeAXElement({
        "AXTitle": title,
        "AXPosition": pos,
        "AXSize": size,
        "AXMinimized": minimized,
    })
    if close_button:
        element.attrs["AXCloseButton"] = _FakeAXElement({})
    return element


def _ax_app(windows, focused=None):
    """An AX application element holding ``windows``."""
    element = _FakeAXElement({"AXWindows": list(windows)})
    if focused is not None:
        element.attrs["AXFocusedWindow"] = focused
    return element


def _two_app_setup(*, scale=2.0, trusted=True):
    """Safari (pid 100, frontmost, window 42 'Start Page') and
    Notes (pid 200, window 77 'Meeting Notes'). Returns
    (provider, quartz, services, safari, notes)."""
    quartz = _FakeQuartz(
        scale=scale,
        windows=[_window(42, "Start Page", pid=100, owner="Safari"),
                 _window(77, "Meeting Notes", pid=200, owner="Notes",
                         bounds=(200, 100, 300, 200))])
    safari_window = _ax_window("Start Page")
    notes_window = _ax_window("Meeting Notes", pos=(200, 100),
                              size=(300, 200))
    services = _FakeAppServices(
        trusted=trusted,
        app_elements={100: _ax_app([safari_window],
                                  focused=safari_window),
                      200: _ax_app([notes_window],
                                   focused=notes_window)})
    safari = _FakeRunningApp("Safari", 100, active=True)
    notes = _FakeRunningApp("Notes", 200)
    workspace = _FakeWorkspace([safari, notes], frontmost=safari)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    return provider, quartz, services, safari, notes


# ----------------------------------------------------------------------
# list_windows
# ----------------------------------------------------------------------

def test_list_windows_filters_layers_untitled_and_keeps_order():
    """Layer-25 system windows and untitled entries are excluded;
    titled layer-0 windows come back frontmost-first as
    (window_number, title)."""
    quartz = _FakeQuartz(windows=[
        _window(7, "Menu Bar", layer=25),
        _window(42, "Safari", pid=100),
        _window(43, None, pid=100),  # untitled desktop element
        _window(44, "  ", pid=100),  # blank title
        _window(45, "Notes", pid=200, onscreen=False),
        _window(46, "Terminal", pid=300),
    ])
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    assert provider.list_windows() == [(42, "Safari"), (46, "Terminal")]


def test_list_windows_empty_when_unreadable():
    quartz = _FakeQuartz(windows=[])
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    assert provider.list_windows() == []
    provider = MacNative()  # Linux here: no Quartz to load
    assert provider.list_windows() == []


def test_windows_unknown_method_is_unhandled():
    provider, _quartz, _services, _s, _n = _two_app_setup()
    assert provider.windows("explode") == (False, None)
    assert provider.windows("list_windows") == (
        True, [(42, "Start Page"), (77, "Meeting Notes")])


# ----------------------------------------------------------------------
# foreground
# ----------------------------------------------------------------------

def test_foreground_title_rect_process_retina():
    """Frontmost app + AX focused window: title, rect in true
    pixels (points x scale 2.0, Y flipped on the 900pt-high main
    display), process from the CG owner name, hwnd = CG number."""
    provider, _quartz, _services, _s, _n = _two_app_setup(scale=2.0)
    fg = provider.foreground()
    assert fg == {"hwnd": 42, "title": "Start Page",
                  "rect": (20, 1660, 220, 1760), "process": "Safari"}


def test_foreground_no_frontmost_app_is_none():
    quartz = _FakeQuartz(windows=[_window(42, "Safari", pid=100)])
    services = _FakeAppServices(app_elements={})
    workspace = _FakeWorkspace([], frontmost=None)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    assert provider.foreground() is None


def test_foreground_unreadable_title_is_none_never_empty():
    """The focused window's title cannot be read: the whole
    foreground is unknown (None), never an empty title."""
    quartz = _FakeQuartz(windows=[_window(42, "Safari", pid=100)])
    untitled = _FakeAXElement({"AXPosition": (10, 20),
                               "AXSize": (100, 50)})
    services = _FakeAppServices(
        app_elements={100: _ax_app([untitled], focused=untitled)})
    safari = _FakeRunningApp("Safari", 100, active=True)
    workspace = _FakeWorkspace([safari], frontmost=safari)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    assert provider.foreground() is None


def test_foreground_unknown_process_is_none_not_invented():
    """The CG list has no entry for the frontmost app's PID:
    the title/rect still come from AX, but the process name is
    None — never invented."""
    quartz = _FakeQuartz(windows=[])  # no CG entry for pid 100
    window = _ax_window("Start Page")
    services = _FakeAppServices(
        app_elements={100: _ax_app([window], focused=window)})
    safari = _FakeRunningApp("Safari", 100, active=True)
    workspace = _FakeWorkspace([safari], frontmost=safari)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    fg = provider.foreground()
    assert fg["title"] == "Start Page"
    assert fg["rect"] == (20, 1660, 220, 1760)
    assert fg["hwnd"] is None
    assert fg["process"] is None


# ----------------------------------------------------------------------
# Actions
# ----------------------------------------------------------------------

def test_focus_activates_raises_and_verifies_by_readback():
    provider, _quartz, services, _safari, notes = _two_app_setup()
    assert provider.list_windows()  # populate the title cache
    receipt = provider.focus_window(77)
    assert receipt == "Focused window: Meeting Notes"
    assert ("activate", 1) in notes.calls
    assert ("perform", "AXRaise") in services.calls
    # Read-back: the frontmost app really is Notes now.
    assert provider.foreground()["title"] == "Meeting Notes"


def test_minimize_sets_attribute_and_verifies():
    provider, _quartz, services, _safari, _notes = _two_app_setup()
    provider.list_windows()
    receipt = provider.minimize_window(42)
    assert receipt == "Minimized window: Start Page"
    assert ("set", "AXMinimized", True) in services.calls


def test_maximize_sizes_to_display_and_says_so():
    """macOS has no true maximise: the receipt must say the window
    was sized to the display, and the AX calls must set the main
    display's bounds (1440x900 points here, scale 1.0)."""
    provider, _quartz, services, _safari, _notes = _two_app_setup(
        scale=1.0)
    provider.list_windows()
    receipt = provider.maximize_window(42)
    assert receipt == ("Maximized window: Start Page — sized to the "
                       "display (macOS has no true maximise).")
    assert ("set", "AXPosition", (0, 0)) in services.calls
    assert ("set", "AXSize", (1440, 900)) in services.calls


def test_close_presses_button_and_polls_until_gone():
    """Pressing the close button removes the window from the live
    list, so the polled receipt is a real close — not a request."""
    provider, quartz, services, _safari, _notes = _two_app_setup()

    def _on_press(element, action):
        quartz.windows = [w for w in quartz.windows
                          if w["kCGWindowNumber"] != 42]

    services.on_press = _on_press
    provider.list_windows()
    receipt = provider.close_window(42)
    assert receipt == "Closed window: Start Page"
    assert ("perform", "AXPress") in services.calls


def test_close_button_missing_is_honest_failure():
    provider, _quartz, _services, _safari, _notes = _two_app_setup()
    provider.list_windows()
    # Notes' window keeps its button; rebuild Safari's without one.
    services = provider._ax_services()
    safari_window = services.app_elements[100].attrs["AXWindows"][0]
    del safari_window.attrs["AXCloseButton"]
    receipt = provider.close_window(42)
    assert receipt == ("Window 'Start Page' has no close button VYUK "
                       "can press, so it was left open.")


def test_close_request_not_close_when_window_stays_open():
    """The press lands but the window stays listed (unsaved
    changes): the receipt says the request was sent, not that
    the window closed."""
    provider, _quartz, _services, _safari, _notes = _two_app_setup()
    provider.list_windows()
    receipt = provider.close_window(42)
    assert receipt == ("Sent close request to window: Start Page — it "
                       "is still open, so the app may be asking about "
                       "unsaved changes.")


def test_window_dying_between_list_and_action_names_it():
    """The window was listed, then died before the action: the
    failure names it from the list cache and says nothing was
    done — never an action at stale coordinates."""
    provider, quartz, _services, _safari, _notes = _two_app_setup()
    assert provider.list_windows() == [(42, "Start Page"),
                                       (77, "Meeting Notes")]
    quartz.windows = [w for w in quartz.windows
                      if w["kCGWindowNumber"] != 77]
    assert provider.focus_window(77) == (
        "Window 'Meeting Notes' (window 77) is no longer open, so it "
        "could not be focused.")
    assert provider.close_window(77) == (
        "Window 'Meeting Notes' (window 77) is no longer open, so it "
        "could not be closed.")


def test_window_never_listed_dying_names_number_only():
    provider, quartz, _services, _safari, _notes = _two_app_setup()
    assert provider.focus_window(999) == (
        "Window 999 is no longer open, so it could not be focused.")


# ----------------------------------------------------------------------
# terminate
# ----------------------------------------------------------------------

def test_terminate_matches_substring_case_insensitive_counts_gone():
    quartz = _FakeQuartz(windows=[])
    services = _FakeAppServices()
    safari = _FakeRunningApp("Safari", 100)
    helper = _FakeRunningApp("Safari Helper", 300)
    notes = _FakeRunningApp("Notes", 200)
    workspace = _FakeWorkspace([safari, helper, notes],
                               frontmost=safari)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    assert provider.terminate_application("safari") == 2
    assert [a.localizedName() for a in workspace.runningApplications()] \
        == ["Notes"]
    assert provider.terminate_application("firefox") == 0
    assert provider.terminate_application("") == 0


def test_terminate_matched_but_unclosable_counts_zero():
    """A matched app whose terminate() fails and stays running is
    not counted as closed."""
    quartz = _FakeQuartz(windows=[])
    services = _FakeAppServices()
    stubborn = _StubbornApp("Stubborn", 400)
    workspace = _FakeWorkspace([stubborn], frontmost=stubborn)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    assert provider.terminate_application("stubborn") == 0
    assert workspace.runningApplications() == [stubborn]


# ----------------------------------------------------------------------
# Trust
# ----------------------------------------------------------------------

def test_accessibility_denied_hint_names_settings_path():
    hint = accessibility_denied_hint("darwin")
    assert hint == (
        "macOS has Accessibility off for VYUK, so window control "
        "cannot be delivered — open System Settings → Privacy & "
        "Security → Accessibility and turn on VYUK.")
    assert accessibility_denied_hint("win32") is None
    assert accessibility_denied_hint("linux") is None


def test_untrusted_actions_undeliverable_with_settings_path():
    provider, _quartz, _services, _safari, _notes = _two_app_setup(
        trusted=False)
    provider.list_windows()
    for receipt in (provider.focus_window(42),
                    provider.minimize_window(42),
                    provider.maximize_window(42),
                    provider.close_window(42)):
        assert "Accessibility" in receipt
        assert "System Settings" in receipt
        assert "Privacy & Security" in receipt
        assert "VYUK" in receipt


def test_untrusted_reads_still_work():
    """Listing and foreground are reads, not control: they still
    answer when Accessibility is untrusted."""
    provider, _quartz, _services, _safari, _notes = _two_app_setup(
        trusted=False)
    assert provider.list_windows() == [(42, "Start Page"),
                                       (77, "Meeting Notes")]
    assert provider.foreground()["title"] == "Start Page"
    assert provider.screen_size() == (2880, 1800)


def test_terminate_needs_no_accessibility_trust():
    """NSRunningApplication.terminate is not AX control: it still
    runs untrusted."""
    provider, _quartz, _services, _safari, notes = _two_app_setup(
        trusted=False)
    assert provider.terminate_application("notes") == 1


# ----------------------------------------------------------------------
# Backend wiring
# ----------------------------------------------------------------------

def test_backend_os_windows_absent_is_unhandled(monkeypatch):
    backend = MacBackend()
    assert backend._os_windows("list_windows") == (False, None)
    assert "isn't available" in backend.window_control("list")


def test_backend_window_control_end_to_end(monkeypatch):
    provider, _quartz, _services, _safari, _notes = _two_app_setup()
    _patch_frameworks(monkeypatch, _fake_frameworks(
        _quartz, appkit=_fake_appkit(
            _FakeWorkspace([_safari, _notes], frontmost=_safari)),
        services=_services))
    backend = MacBackend()
    assert backend.window_control("list") == (
        "Open windows (2):\n• Start Page\n• Meeting Notes")
    assert backend.enum_windows() == [(42, "Start Page"),
                                      (77, "Meeting Notes")]
    assert backend.foreground_title() == "Start Page"
    assert backend.foreground_window_rect() == (20, 1660, 220, 1760)
    assert backend.foreground_process_name() == "Safari"
    assert backend.screen_size() == (2880, 1800)
    assert backend.window_control("focus", "Meeting") == \
        "Focused window: Meeting Notes"
    assert backend.foreground_title() == "Meeting Notes"


def test_backend_close_application_counts_honestly(monkeypatch):
    provider, quartz, services, safari, notes = _two_app_setup()
    workspace = _FakeWorkspace([safari, notes], frontmost=safari)
    _patch_frameworks(monkeypatch, _fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    backend = MacBackend()
    assert backend.close_application("notes", confirm=False).startswith(
        "Blocked by VYUK's trust layer")
    assert backend.close_application("notes", confirm=True) == (
        "Closed 1 process(es) matching 'notes'. Confirmed closed: "
        "all 1 terminated process(es) are gone.")
    assert backend.close_application("firefox", confirm=True) == \
        "No running process matches 'firefox'."


def test_backend_injected_windows_seam_wins(monkeypatch):
    """An injected windows seam serves the list while the lazy
    native provider is never built — seams win."""
    seam = {"list_windows": lambda: [(9, "Seam Window")]}
    backend = MacBackend(seams={"windows": seam})
    assert backend.window_control("list") == \
        "Open windows (1):\n• Seam Window"
    assert backend._mac_native is None  # the _os path never ran


def test_backend_windows_untrusted_receipt(monkeypatch):
    provider, quartz, services, safari, notes = _two_app_setup(
        trusted=False)
    workspace = _FakeWorkspace([safari, notes], frontmost=safari)
    _patch_frameworks(monkeypatch, _fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    backend = MacBackend()
    receipt = backend.window_control("focus", "Start")
    assert "Accessibility" in receipt
    assert "System Settings" in receipt


# ----------------------------------------------------------------------
# Grab re-point decision (3b): the grab keeps its CG-list resolution
# ----------------------------------------------------------------------

def test_grab_still_crops_when_ax_title_unreadable():
    """The grab's frontmost resolution is the CG window list, not
    foreground(): an unreadable AX title must not turn a working
    foreground crop into a full-screen grab."""
    quartz = _FakeQuartz(
        main_bounds=(0, 0, 8, 6), scale=1.0,
        windows=[{"kCGWindowNumber": 42, "kCGWindowLayer": 0,
                  "kCGWindowIsOnscreen": True,
                  "kCGWindowBounds": {"X": 2, "Y": 1, "Width": 4,
                                      "Height": 3}}])
    untitled = _FakeAXElement({"AXPosition": (2, 1),
                               "AXSize": (4, 3)})
    services = _FakeAppServices(
        app_elements={100: _ax_app([untitled], focused=untitled)})
    safari = _FakeRunningApp("Safari", 100, active=True)
    workspace = _FakeWorkspace([safari], frontmost=safari)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    assert provider.foreground() is None  # AX title unreadable
    image = provider.grab(full_screen=False)
    assert isinstance(image, Image.Image)
    assert image.size == (4, 3)  # the CG window's crop, not 8x6
    assert provider.last_grab_info()["cropped"] is True
    assert quartz.create_image_calls[0][2] == 42
