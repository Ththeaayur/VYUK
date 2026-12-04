"""Mac Phase 3c — accessibility (tests/test_mac_phase3_accessibility.py).

Covers what Phase 3c wired, headless, on Linux with faked pyobjc
frameworks injected into ``MacNative`` — no real Mac exists
(D-MAC-6), so a live Mac run of the AXUIElement tree walk, the
press/value actions, the trust probe and the Retina conversion
stays UNVERIFIED; these tests prove the seam's SHAPE: the dict
shape and role mapping, the pixel rects, the depth/node caps, the
hard password rule, find/click/set_value/focused/element_at, the
dead-element re-resolution, and the trust gate (which refuses ALL
six methods and names the Settings path).

Hermetic by construction: the fake frameworks are plain namespaces
(no ``sys.modules`` patching of real modules, no filesystem, no
network); the backend-level tests monkeypatch
``MacNative._load_frameworks`` so ``MacBackend``'s lazy provider
sees the fakes, the way the Phase 3a/3b tests do. Phase 1/2/3a/3b
test files are untouched.

3d dependency recorded here and in the provider: ``set_value`` is
value-attribute only — when an element does not support
``kAXValueAttribute`` the method refuses (False, None) and the
mixin refuses honestly. The focus-and-type fallback needs the 3d
input engine; no typing is implemented in 3c.
"""

import types

from core.platform._macos_native import (
    MacNative,
    pixels_point_to_quartz,
)
from core.platform.macos import MacBackend


# ----------------------------------------------------------------------
# Fake pyobjc frameworks (3b pattern, extended for AX)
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
    """A fake Quartz module: main-display geometry + the window
    list, nothing else (no grab is exercised here)."""

    def __init__(self, *, main_bounds=(0, 0, 1440, 900), scale=2.0,
                 windows=None):
        self.main_bounds = main_bounds
        self.scale = scale
        self.windows = list(windows or [])
        self.kCGWindowListOptionOnScreenOnly = 1
        self.kCGNullWindowID = 0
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
    system-wide element, element-at-position, and the AX
    constants as their real CFString values.

    ``fail_press`` / ``unsettable`` are sets of elements whose
    press / value-set fails (a dead element, an unsupported
    field); ``pressed`` records every element a press landed on;
    ``element_at_calls`` records the AX points element_at was
    asked about."""

    def __init__(self, *, trusted=True, app_elements=None,
                 system_wide=None, element_at_result=None,
                 on_element_at=None):
        self.trusted = trusted
        self.app_elements = dict(app_elements or {})
        self.system_wide = system_wide
        self.element_at_result = element_at_result
        self.on_element_at = on_element_at
        self.calls = []
        self.pressed = []
        self.element_at_calls = []
        self.fail_press = set()
        self.unsettable = set()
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

    def AXUIElementCopyElementAtPosition(self, element, x, y):
        self.element_at_calls.append((x, y))
        if self.on_element_at is not None:
            result = self.on_element_at(x, y)
        else:
            result = self.element_at_result
        if result is None:
            return (1, None)
        return (0, result)

    def AXUIElementCopyAttributeValue(self, element, attr):
        self.calls.append(("copy", attr))
        if element is None:
            return (1, None)
        if attr not in element.attrs:
            return (2, None)  # kAXErrorNoValue
        return (0, element.attrs[attr])

    def AXUIElementSetAttributeValue(self, element, attr, value):
        self.calls.append(("set", attr, value))
        if element in self.unsettable:
            return 1  # kAXErrorFailure — unsupported attribute
        element.attrs[attr] = value
        return 0

    def AXUIElementPerformAction(self, element, action):
        self.calls.append(("perform", action))
        self.pressed.append(element)
        if element in self.fail_press:
            return 1  # kAXErrorFailure — the element is dead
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


def _ax_app(windows, focused=None):
    """An AX application element holding ``windows``."""
    element = _FakeAXElement({"AXWindows": list(windows)})
    if focused is not None:
        element.attrs["AXFocusedWindow"] = focused
    return element


# ----------------------------------------------------------------------
# The fake desktop: Safari "Start Page" with a 3-level tree
# ----------------------------------------------------------------------

def _safari_tree():
    """(window, elements) — the AX hierarchy under Safari's
    'Start Page' window. Rects are in AX points; at scale 2.0 on
    a 900pt-high main display the pixel rects are:

    window (10,20)+(100,50)   -> (20,1660,220,1760)
    Toolbar (10,20)+(100,10)  -> (20,1740,220,1760)
    Save (12,22)+(20,6)       -> (24,1744,64,1756)
    Cancel (34,22)+(20,6)     -> (68,1744,108,1756)
    More (60,22)+(30,6)       -> (120,1744,180,1756)
    Help (62,23)+(10,4)       -> (124,1746,144,1754)
    Username (10,32)+(60,8)   -> (20,1720,140,1736)
    Password (10,42)+(60,8)   -> (20,1700,140,1716)
    Welcome (10,52)+(40,6)    -> (20,1684,100,1696)
    unnamed (10,60)+(40,6)    -> (20,1668,100,1680)
    Mystery (10,64)+(10,4)    -> (20,1664,40,1672)
    Swatch (10,70)+(10,4)     -> (20,1660,40,1668)
    Doc (70,32)+(20,8)        -> (140,1720,180,1736)
    """
    save = _ax_el("AXButton", "Save", pos=(12, 22), size=(20, 6))
    cancel = _ax_el("AXButton", "Cancel", pos=(34, 22), size=(20, 6))
    help_btn = _ax_el("AXButton", "Help", pos=(62, 23), size=(10, 4))
    more = _ax_el("AXGroup", "More", pos=(60, 22), size=(30, 6),
                  children=[help_btn])
    toolbar = _ax_el("AXGroup", "Toolbar", pos=(10, 20), size=(100, 10),
                     children=[save, cancel, more])
    username = _ax_el("AXTextField", "Username", pos=(10, 32),
                      size=(60, 8), value="aayur")
    password = _ax_el("AXSecureTextField", "Password", pos=(10, 42),
                      size=(60, 8))
    welcome = _ax_el("AXStaticText", "Welcome", pos=(10, 52),
                     size=(40, 6))
    unnamed = _ax_el("AXGroup", pos=(10, 60), size=(40, 6))
    mystery = _ax_el(None, "Mystery", pos=(10, 64), size=(10, 4))
    swatch = _ax_el("AXColorWell", "Swatch", pos=(10, 70), size=(10, 4))
    doc = _ax_el("AXButton", "Doc", description="Open the document",
                 pos=(70, 32), size=(20, 8))
    window = _ax_el("AXWindow", "Start Page", pos=(10, 20),
                    size=(100, 50),
                    children=[toolbar, username, password, welcome,
                              unnamed, mystery, swatch, doc])
    elements = {"window": window, "toolbar": toolbar, "save": save,
                "cancel": cancel, "more": more, "help": help_btn,
                "username": username, "password": password,
                "welcome": welcome, "unnamed": unnamed,
                "mystery": mystery, "swatch": swatch, "doc": doc}
    return window, elements


def _three_level_setup(*, scale=2.0, trusted=True, focused="username",
                       element_at="save"):
    """Safari (pid 100, frontmost, window 42 'Start Page') and
    Notes (pid 200, window 77 'Meeting Notes'). Returns
    (provider, quartz, services, elements, safari, notes)."""
    quartz = _FakeQuartz(
        scale=scale,
        windows=[_window(42, "Start Page", pid=100, owner="Safari"),
                 _window(77, "Meeting Notes", pid=200, owner="Notes",
                         bounds=(200, 100, 300, 200))])
    safari_window, elements = _safari_tree()
    notes_window = _ax_el(
        "AXWindow", "Meeting Notes", pos=(200, 100), size=(300, 200),
        children=[_ax_el("AXStaticText", "Note body",
                         pos=(210, 110), size=(100, 20))])
    system_wide = _FakeAXElement({})
    if focused is not None:
        system_wide.attrs["AXFocusedUIElement"] = elements[focused]
    services = _FakeAppServices(
        trusted=trusted,
        app_elements={100: _ax_app([safari_window],
                                  focused=safari_window),
                      200: _ax_app([notes_window],
                                   focused=notes_window)},
        system_wide=system_wide,
        element_at_result=(elements[element_at]
                           if element_at is not None else None))
    safari = _FakeRunningApp("Safari", 100, active=True)
    notes = _FakeRunningApp("Notes", 200)
    workspace = _FakeWorkspace([safari, notes], frontmost=safari)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    return provider, quartz, services, elements, safari, notes


def _backend_setup(monkeypatch, **kwargs):
    """A MacBackend whose lazy provider sees the fakes, plus the
    setup tuple. Returns (backend, provider, quartz, services,
    elements, safari, notes) — provider here is the setup's own
    instance (the backend builds its own against the same
    fakes)."""
    provider, quartz, services, elements, safari, notes = \
        _three_level_setup(**kwargs)
    workspace = _FakeWorkspace([safari, notes], frontmost=safari)
    _patch_frameworks(monkeypatch, _fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    return (MacBackend(), provider, quartz, services, elements,
            safari, notes)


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


def _flatten(node):
    """All dicts in a walked tree, in tree order."""
    if node is None:
        return []
    out = [node]
    for child in node.get("children") or []:
        out.extend(_flatten(child))
    return out


# ----------------------------------------------------------------------
# Pure geometry
# ----------------------------------------------------------------------

def test_pixels_point_to_quartz_flips_y_and_scales():
    """Top-left pixels -> AX points: x/scale, and y flipped
    around the main display's height (900pt, scale 2.0)."""
    assert pixels_point_to_quartz(100, 1700, 900, 2.0) == (50.0, 50.0)
    assert pixels_point_to_quartz(0, 0, 900, 2.0) == (0.0, 900.0)
    assert pixels_point_to_quartz(2880, 1800, 900, 2.0) == (1440.0, 0.0)
    assert pixels_point_to_quartz(100, 100, 900, 1.0) == (100.0, 800.0)
    assert pixels_point_to_quartz(100, 100, 900, 0) is None
    assert pixels_point_to_quartz("x", 100, 900, 2.0) is None


# ----------------------------------------------------------------------
# Tree walk
# ----------------------------------------------------------------------

def test_tree_shape_mapped_types_and_retina_rects():
    """The walked dicts use the _common shape exactly, map roles
    to Windows-style types, and carry true-pixel rects (points x
    scale 2.0, Y flipped on the 900pt-high main display)."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    handled, root = provider.a11y("tree", "Start Page")
    assert handled is True
    assert set(root) == {"name", "class_name", "control_type",
                         "rect", "enabled", "visible", "is_password",
                         "value", "children"}
    assert root["name"] == "Start Page"
    assert root["class_name"] == "AXWindow"
    assert root["control_type"] == "Window"
    assert root["rect"] == (20, 1660, 220, 1760)
    assert root["enabled"] is True
    assert root["visible"] is True
    assert root["is_password"] is False
    assert root["value"] == ""
    assert [c["name"] for c in root["children"]] == [
        "Toolbar", "Username", "Password", "Welcome", "", "Mystery",
        "Swatch", "Doc"]
    save = _by_name(root, "Save")
    assert save["control_type"] == "Button"
    assert save["class_name"] == "AXButton"
    assert save["rect"] == (24, 1744, 64, 1756)
    assert _by_name(root, "Username")["control_type"] == "Edit"
    assert _by_name(root, "Username")["value"] == "aayur"
    assert _by_name(root, "Username")["rect"] == (20, 1720, 140, 1736)
    assert _by_name(root, "Welcome")["control_type"] == "Text"
    assert _by_name(root, "Toolbar")["control_type"] == "Group"
    assert _by_name(root, "Help")["rect"] == (124, 1746, 144, 1754)
    assert _by_name(root, "Doc")["rect"] == (140, 1720, 180, 1736)
    assert len(_flatten(root)) == 13


def test_tree_unnamed_node_has_empty_name_never_none():
    """A node with neither title nor description gets name ""
    (the mixin renders it as "(unnamed)"), not None."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    unnamed = _by_name(root, "")
    assert unnamed is not None
    assert unnamed["name"] == ""
    assert unnamed["control_type"] == "Group"


def test_tree_unmapped_role_passes_through_raw():
    """A role with no Windows-style mapping keeps its AX role
    string as control_type — never ""."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    swatch = _by_name(root, "Swatch")
    assert swatch["control_type"] == "AXColorWell"
    assert swatch["class_name"] == "AXColorWell"


def test_tree_empty_title_reads_foreground_window():
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    handled, root = provider.a11y("tree", "")
    assert handled is True
    assert root["name"] == "Start Page"


def test_tree_missing_window_is_none():
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    assert provider.a11y("tree", "No such window") == (True, None)


def test_tree_ambiguous_title_is_none():
    """Two windows with the same title: never guess one."""
    quartz = _FakeQuartz(windows=[
        _window(42, "Notes", pid=100),
        _window(77, "Notes", pid=200, bounds=(200, 100, 300, 200)),
    ])
    services = _FakeAppServices(app_elements={})
    safari = _FakeRunningApp("Safari", 100, active=True)
    notes = _FakeRunningApp("Notes", 200)
    workspace = _FakeWorkspace([safari, notes], frontmost=safari)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    assert provider.a11y("tree", "Notes") == (True, None)
    # A substring that matches exactly one window still resolves.
    assert provider.a11y("tree", "Note") == (True, None)  # both match


def test_tree_substring_title_resolves_single_match():
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    handled, root = provider.a11y("tree", "Start")
    assert handled is True
    assert root["name"] == "Start Page"


def test_tree_depth_cap_marks_truncation():
    """Depth cap 2: the depth-3 Help button is not walked, and
    the root dict carries truncated=True."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    handled, root = provider.a11y_tree("Start Page", max_depth=2)
    assert handled is True
    assert _by_name(root, "Help") is None
    assert _by_name(root, "More") is not None
    assert root["truncated"] is True
    assert len(_flatten(root)) == 12


def test_tree_node_cap_marks_truncation():
    """Node cap 5: only the first five nodes in tree order are
    walked, and the root dict carries truncated=True."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    handled, root = provider.a11y_tree("Start Page", max_nodes=5)
    assert handled is True
    names = [n["name"] for n in _flatten(root)]
    assert names == ["Start Page", "Toolbar", "Save", "Cancel",
                     "More"]
    assert root["truncated"] is True


def test_tree_no_truncation_without_caps_hit():
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    assert "truncated" not in root


# ----------------------------------------------------------------------
# Password rule (HARD)
# ----------------------------------------------------------------------

def test_password_rule_via_tree():
    """Secure field -> True; plain text field -> False; an
    element whose role cannot be read -> None (UNKNOWN, never
    False)."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    assert _by_name(root, "Password")["is_password"] is True
    assert _by_name(root, "Password")["control_type"] == "Edit"
    assert _by_name(root, "Username")["is_password"] is False
    assert _by_name(root, "Mystery")["is_password"] is None
    assert _by_name(root, "Mystery")["control_type"] == ""


def test_password_verdict_live_ax_element(monkeypatch):
    """MacBackend._password_verdict also accepts a real AX
    element object: role via kAXRoleAttribute through the
    provider, by the same rule."""
    backend, _p, _q, _s, elements, _safari, _notes = _backend_setup(
        monkeypatch)
    # The backend builds its own provider against the same fakes.
    assert backend._password_verdict(elements["password"]) is True
    assert backend._password_verdict(elements["username"]) is False
    assert backend._password_verdict(elements["mystery"]) is None
    assert backend._password_verdict(elements["save"]) is False
    # The dict paths are unchanged.
    assert backend._password_verdict({"is_password": True}) is True
    assert backend._password_verdict({"is_password": False}) is False
    assert backend._password_verdict(
        {"control_type": "AXSecureTextField"}) is True
    assert backend._password_verdict({}) is None
    assert backend._password_verdict(None) is None


def test_uia_type_text_refuses_secure_field(monkeypatch):
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch)
    assert backend.uia_type_text("Password", "hunter2") == (
        "That's a password field — passwords are yours to type, "
        "I won't. Everything else in the window I can fill for "
        "you.")


def test_type_text_focused_gate(monkeypatch):
    """type_text refuses on a secure focused field, refuses on a
    role-unreadable focused field (UNKNOWN), and falls through
    to the (unwired) input seam on a plain field."""
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch, focused="password")
    assert backend.type_text("hello") == (
        "That's a password field — passwords are yours to type, "
        "I won't.")
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch, focused="mystery")
    assert backend.type_text("hello") == (
        "I can't verify the focused field isn't a password field, "
        "so I won't type into it.")
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch, focused="username")
    assert "isn't available" in backend.type_text("hello")


def test_type_text_no_focused_element_falls_through(monkeypatch):
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch, focused=None)
    assert "isn't available" in backend.type_text("hello")


# ----------------------------------------------------------------------
# Find
# ----------------------------------------------------------------------

def test_find_substring_match_and_empty():
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    handled, found = provider.a11y("find", "Start Page", "save", "")
    assert handled is True
    assert [el["name"] for el in found] == ["Save"]
    _handled, found = provider.a11y("find", "Start Page", "zzz", "")
    assert found == []


def test_find_description_fallback():
    """'document' is in Doc's description, not its name — the
    description is a fallback haystack."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    _handled, found = provider.a11y("find", "Start Page", "document",
                                    "")
    assert [el["name"] for el in found] == ["Doc"]
    _handled, found = provider.a11y("find", "Start Page", "doc", "")
    assert [el["name"] for el in found] == ["Doc"]


def test_find_control_type_mapped_and_raw_role():
    """The control_type filter matches the mapped Windows-style
    type AND the raw AX role, so callers using either find it."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    _h, by_mapped = provider.a11y("find", "Start Page", "e", "Button")
    _h, by_raw = provider.a11y("find", "Start Page", "e", "AXButton")
    assert [el["name"] for el in by_mapped] == [
        "Save", "Cancel", "Help", "Doc"]
    assert [el["name"] for el in by_raw] == [
        "Save", "Cancel", "Help", "Doc"]
    _h, edits = provider.a11y("find", "Start Page", "", "Edit")
    assert [el["name"] for el in edits] == ["Username", "Password"]
    _h, none = provider.a11y("find", "Start Page", "e", "CheckBox")
    assert none == []


def test_find_missing_window_is_none():
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    assert provider.a11y("find", "No such window", "Save", "") == \
        (True, None)


def test_find_cap_is_fifty():
    """A window with more than 50 matching controls returns at
    most 50 dicts, in tree order."""
    many = [_ax_el("AXButton", f"Item {i:02d}", pos=(10 + i, 20),
                   size=(5, 5)) for i in range(60)]
    window = _ax_el("AXWindow", "Crowded", pos=(0, 0), size=(500, 50),
                    children=many)
    quartz = _FakeQuartz(windows=[_window(9, "Crowded", pid=100)])
    services = _FakeAppServices(
        app_elements={100: _ax_app([window], focused=window)})
    safari = _FakeRunningApp("Safari", 100, active=True)
    workspace = _FakeWorkspace([safari], frontmost=safari)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_fake_appkit(workspace), services=services))
    _handled, found = provider.a11y("find", "Crowded", "Item", "")
    assert len(found) == 50
    assert found[0]["name"] == "Item 00"
    assert found[-1]["name"] == "Item 49"


# ----------------------------------------------------------------------
# Click
# ----------------------------------------------------------------------

def test_click_presses_live_element(monkeypatch):
    provider, _q, services, _els, _safari, _notes = \
        _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    save = _by_name(root, "Save")
    assert provider.a11y("click", save) == (True, None)
    assert ("perform", "AXPress") in services.calls
    assert services.pressed == [_els["save"]]


def test_click_backend_receipt(monkeypatch):
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch)
    assert backend.uia_click_control("Save") == (
        "Clicked 'Save' (Button) at (24,1744)–(64,1756) in the "
        "foreground window.")


def test_click_unknown_dict_refuses():
    """A dict with no live record (never walked, or from another
    provider) cannot be resolved to an AX element: refuse,
    never click at its coordinates."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    ghost = {"name": "Ghost", "class_name": "AXButton",
             "control_type": "Button", "rect": (0, 0, 10, 10),
             "enabled": True, "visible": True, "is_password": False,
             "value": "", "children": []}
    assert provider.a11y("click", ghost) == (False, None)
    assert provider.a11y("click", "not a dict") == (False, None)


def test_click_dead_element_refuses_honestly():
    """The stored element's press fails AND the window walk no
    longer finds a (role, name, rect) match: (False, None) —
    never a click at the stale coordinates."""
    provider, _q, services, elements, _safari, _notes = \
        _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    save = _by_name(root, "Save")
    services.fail_press.add(elements["save"])
    # The button died: remove it from the toolbar's children.
    toolbar = elements["toolbar"]
    toolbar.attrs["AXChildren"] = [
        c for c in toolbar.attrs["AXChildren"]
        if c is not elements["save"]]
    assert provider.a11y("click", save) == (False, None)


def test_click_reresolves_to_replacement_element():
    """The stored element's press fails, but the window walk
    finds a fresh element with the same (role, name, rect): the
    press lands on the replacement."""
    provider, _q, services, elements, _safari, _notes = \
        _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    save = _by_name(root, "Save")
    services.fail_press.add(elements["save"])
    replacement = _ax_el("AXButton", "Save", pos=(12, 22),
                         size=(20, 6))
    toolbar = elements["toolbar"]
    toolbar.attrs["AXChildren"] = [
        replacement if c is elements["save"] else c
        for c in toolbar.attrs["AXChildren"]]
    assert provider.a11y("click", save) == (True, None)
    assert replacement in services.pressed


# ----------------------------------------------------------------------
# set_value
# ----------------------------------------------------------------------

def test_set_value_attribute_path(monkeypatch):
    provider, _q, _s, elements, _safari, _notes = _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    username = _by_name(root, "Username")
    assert provider.a11y("set_value", username, "bob") == (True, None)
    assert elements["username"].attrs["AXValue"] == "bob"
    assert ("set", "AXValue", "bob") in _s.calls


def test_set_value_backend_receipt_never_echoes(monkeypatch):
    """The receipt reports the character count only — the typed
    text is never echoed (it may be sensitive)."""
    backend, _p, _q, _s, elements, _safari, _notes = _backend_setup(
        monkeypatch)
    receipt = backend.uia_type_text("Username", "bob")
    assert receipt == ("Typed 3 character(s) into 'Username' (Edit) "
                       "in the foreground window.")
    assert "bob" not in receipt
    assert elements["username"].attrs["AXValue"] == "bob"


def test_set_value_unsupported_refuses(monkeypatch):
    """The field does not support kAXValueAttribute (and the
    re-resolved element is the same unsupported field): refuse
    honestly. The focus-and-type fallback is 3d's — no typing is
    attempted here, and nothing claims the text was typed."""
    provider, _q, services, elements, _safari, _notes = \
        _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    username = _by_name(root, "Username")
    services.unsettable.add(elements["username"])
    assert provider.a11y("set_value", username, "bob") == (False, None)
    backend, _p2, _q2, services2, elements2, _s2, _n2 = \
        _backend_setup(monkeypatch)
    # The backend builds its own provider against the second
    # setup's fakes: mark that setup's field unsupported too.
    services2.unsettable.add(elements2["username"])
    assert "isn't available" in backend.uia_type_text("Username",
                                                      "bob")


# ----------------------------------------------------------------------
# focused / element_at
# ----------------------------------------------------------------------

def test_focused_returns_dict():
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    handled, focused = provider.a11y("focused")
    assert handled is True
    assert focused["name"] == "Username"
    assert focused["control_type"] == "Edit"
    assert focused["is_password"] is False
    assert focused["value"] == "aayur"


def test_focused_none_when_unreadable():
    provider, _q, _s, _els, _safari, _notes = _three_level_setup(
        focused=None)
    assert provider.a11y("focused") == (True, None)


def test_focused_none_without_system_wide():
    quartz = _FakeQuartz(windows=[])
    services = _FakeAppServices(system_wide=None)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, services=services))
    assert provider.a11y("focused") == (True, None)
    assert provider.a11y("element_at", 10, 10) == (True, None)


def test_element_at_converts_pixels_to_points():
    """Pixels (100, 1700) at scale 2.0 on a 900pt display reach
    AXUIElementCopyElementAtPosition as points (50.0, 50.0)."""
    provider, _q, services, _els, _safari, _notes = \
        _three_level_setup()
    handled, element = provider.a11y("element_at", 100, 1700)
    assert handled is True
    assert element["name"] == "Save"
    assert element["control_type"] == "Button"
    assert services.element_at_calls == [(50.0, 50.0)]


def test_element_at_none_and_never_raises():
    provider, _q, _s, _els, _safari, _notes = _three_level_setup(
        element_at=None)
    assert provider.a11y("element_at", 100, 1700) == (True, None)
    assert provider.a11y("element_at", "x", "y") == (True, None)


def test_describe_point_backend(monkeypatch):
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch)
    assert backend.describe_point(100, 1700) == \
        '"Save" (Button) in Start Page'
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch, element_at=None)
    assert backend.describe_point(100, 1700) is None


# ----------------------------------------------------------------------
# Trust
# ----------------------------------------------------------------------

def test_untrusted_all_six_refuse():
    """AX reads need the grant too (unlike 3b windows, where
    reads still worked): untrusted refuses tree, find, click,
    set_value, focused and element_at alike."""
    provider, _q, services, _els, _safari, _notes = \
        _three_level_setup()
    _handled, root = provider.a11y("tree", "Start Page")
    save = _by_name(root, "Save")
    username = _by_name(root, "Username")
    services.trusted = False
    assert provider.a11y("tree", "Start Page") == (False, None)
    assert provider.a11y("find", "Start Page", "Save", "") == \
        (False, None)
    assert provider.a11y("click", save) == (False, None)
    assert provider.a11y("set_value", username, "x") == (False, None)
    assert provider.a11y("focused") == (False, None)
    assert provider.a11y("element_at", 100, 1700) == (False, None)
    assert provider.a11y("explode") == (False, None)


def test_untrusted_probe_missing_proceeds():
    """When the trust probe itself is unavailable (unknown),
    the action's own result is the verdict — never a guessed
    denial."""
    provider, _q, _s, _els, _safari, _notes = _three_level_setup()
    _s.AXIsProcessTrusted = None
    handled, root = provider.a11y("tree", "Start Page")
    assert handled is True
    assert root["name"] == "Start Page"


def test_untrusted_backend_sentence_names_settings(monkeypatch):
    """The backend refusal for an untrusted process names the
    exact Settings path (the 3b undeliverable wording, via the
    provider) on every a11y entry point."""
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch, trusted=False)
    for receipt in (backend.uia_read_tree(),
                    backend.uia_find_control("Save"),
                    backend.uia_click_control("Save"),
                    backend.uia_type_text("Username", "bob")):
        assert "System Settings" in receipt
        assert "Privacy & Security" in receipt
        assert "Accessibility" in receipt
        assert "VYUK" in receipt


def test_trusted_backend_generic_unavailable_without_frameworks():
    """With no frameworks at all the sentence is the generic
    one — the Settings path is the trust gate's wording, not a
    blanket claim."""
    backend = MacBackend()
    assert backend._os_a11y("tree", "") == (False, None)
    assert backend.uia_read_tree() == (
        "Accessibility (the macOS Accessibility API) isn't "
        "available on this system yet — no AXUIElement seam "
        "could be reached, so no controls were read.")


# ----------------------------------------------------------------------
# Backend wiring
# ----------------------------------------------------------------------

def test_backend_os_a11y_unknown_method_is_unhandled(monkeypatch):
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch)
    assert backend._os_a11y("explode") == (False, None)


def test_backend_injected_a11y_seam_wins(monkeypatch):
    """An injected accessibility seam serves the tree while the
    lazy native provider is never built — seams win."""
    seam = {"tree": lambda title: {"name": "Seam Root",
                                   "class_name": "", "control_type": "Pane",
                                   "rect": (0, 0, 10, 10), "enabled": True,
                                   "visible": True, "is_password": False,
                                   "value": "", "children": []}}
    backend = MacBackend(seams={"accessibility": seam})
    assert "Seam Root" in backend.uia_read_tree()
    assert backend._mac_native is None  # the _os path never ran


def test_backend_tree_end_to_end(monkeypatch):
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch)
    text = backend.uia_read_tree("Start Page")
    assert text.startswith(
        "Control tree of window matching 'Start Page' — 13 node(s) "
        "shown (depth ≤ 3, cap 80):")
    assert "• Start Page [Window]" in text
    assert "• Save [Button]" in text
    assert "• Password [Edit]" in text
    assert "• (unnamed) [Group]" in text
    assert "• Help [Button]" in text  # depth 3, within the cap


def test_backend_tree_missing_window_sentence(monkeypatch):
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch)
    assert backend.uia_read_tree("Nope") == (
        "Could not connect to the target window: no window "
        "matching 'Nope' could be read.")
    assert backend.uia_find_control("Save",
                                    window_title="Nope") == (
        "Accessibility (the macOS Accessibility API) isn't "
        "available on this system yet — no AXUIElement seam "
        "could be reached, so no controls were read.")


def test_backend_find_end_to_end(monkeypatch):
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch)
    text = backend.uia_find_control("Save")
    assert text.startswith("Found 1 control(s) matching 'Save' in "
                           "the foreground window:")
    assert ("• Save (Button, class AXButton) at "
            "(24,1744)–(64,1756)") in text
    assert backend.uia_find_control("zzz") == (
        "No control with a name containing 'zzz' was found in the "
        "foreground window.")


def test_backend_focused_element_and_label(monkeypatch):
    backend, _p, _q, _s, _els, _safari, _notes = _backend_setup(
        monkeypatch)
    focused = backend.focused_element()
    assert focused["name"] == "Username"
    assert backend.focused_control_label() == '"Username" (Edit)'
    assert backend.desktop_snapshot() == {
        "fg": "Start Page", "focus": '"Username" (Edit)'}
