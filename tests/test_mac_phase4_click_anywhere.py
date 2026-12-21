"""Mac Phase 4 — click-anywhere on Mac (tests/test_mac_phase4_click_anywhere.py).

Covers what Phase 4 wires, headless, on Linux with faked pyobjc
frameworks injected into ``MacNative`` and stub platform backends —
no real Mac exists (D-MAC-6), so a live Mac run of every click,
grab and AX call stays UNVERIFIED; these tests prove the wiring
SHAPE: the ladder's Mac sources, the Retina geometry, the honest
refusals, and that Windows behaviour is byte-identical.

Staged with the implementation: 4a geometry + capture, 4b click
execution, 4c perception (AX tree as the uia_name source), 4d
ladder glue + vision gate. Phase 1/2/3 test files are untouched.

Hermetic by construction: fake frameworks are plain namespaces
(no ``sys.modules`` patching of real modules, no filesystem, no
network); ``core.platform.get_backend`` is monkeypatched per test
so the process-wide cached backend is never touched.
"""

import types

import pytest
from PIL import Image

from core.desktop import monitors as _monitors
from core.desktop import screen_capture as _sc
from core.platform._macos_native import MacNative
from core.platform.macos import MacBackend


# ----------------------------------------------------------------------
# Fake pyobjc frameworks (same shape as the Phase 3a tests)
# ----------------------------------------------------------------------

class _FakeScreen:
    def __init__(self, frame, scale):
        self._frame = frame
        self._scale = scale

    def frame(self):
        return self._frame

    def backingScaleFactor(self):
        return self._scale


class _FakeNSScreen:
    def __init__(self, screens, main):
        self._screens = screens
        self._main = main

    def screens(self):
        return list(self._screens)

    def mainScreen(self):
        return self._main


class _FakeQuartz:
    """Quartz with one main display; AppKit carries the screens."""

    def __init__(self, main_bounds=(0, 0, 1440, 900), scale=2.0):
        self.main_bounds = main_bounds
        self.scale = scale

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, display_id):
        return self.main_bounds

    def CGDisplayPixelsWide(self, display_id):
        return int(round(self.main_bounds[2] * self.scale))

    def CGDisplayPixelsHigh(self, display_id):
        return int(round(self.main_bounds[3] * self.scale))


def _fake_frameworks(quartz, appkit=None):
    return types.SimpleNamespace(
        Quartz=quartz, AppKit=appkit, ApplicationServices=None)


def _patch_frameworks(monkeypatch, frameworks):
    monkeypatch.setattr(
        MacNative, "_load_frameworks",
        lambda self: (frameworks, ""))


def _two_display_frameworks():
    """Two Retina displays side by side, 1440x900 points each."""
    main = _FakeScreen((0, 0, 1440, 900), 2.0)
    second = _FakeScreen((1440, 0, 1440, 900), 2.0)
    appkit = types.SimpleNamespace(
        NSScreen=_FakeNSScreen([main, second], main))
    return _fake_frameworks(_FakeQuartz(), appkit)


def _mac_backend(monkeypatch):
    """A MacBackend whose native provider sees the fake frameworks."""
    _patch_frameworks(monkeypatch, _two_display_frameworks())
    return MacBackend()


class _StubDarwinBackend:
    """A scripted darwin backend for the capture owner / monitors."""

    name = "darwin"

    def __init__(self, *, image=None, displays=None, bounds=None,
                 fail=None):
        self._image = image
        self._displays = displays
        self._bounds = bounds
        self._fail = fail

    def list_displays(self):
        return self._displays

    def virtual_screen_bounds(self):
        return self._bounds

    def capture_native_image(self, full_screen=False):
        if self._fail is not None:
            raise RuntimeError(self._fail)
        return self._image, {"screen_width": self._image.width,
                             "screen_height": self._image.height}


def _two_display_image():
    """5760x1800: left display dark, right display green, so a
    crop can prove which display it came from."""
    image = Image.new("RGB", (5760, 1800), (10, 20, 30))
    right = Image.new("RGB", (2880, 1800), (0, 200, 0))
    image.paste(right, (2880, 0))
    return image


def _two_displays():
    return [
        {"index": 0, "left": 0, "top": 0, "width": 2880,
         "height": 1800, "scale_x": 2.0, "scale_y": 2.0,
         "primary": True},
        {"index": 1, "left": 2880, "top": 0, "width": 2880,
         "height": 1800, "scale_x": 2.0, "scale_y": 2.0,
         "primary": False},
    ]


# ----------------------------------------------------------------------
# 4a — display enumeration (backend list_displays)
# ----------------------------------------------------------------------

def test_list_displays_two_retina_screens(monkeypatch):
    backend = _mac_backend(monkeypatch)
    displays = backend.list_displays()
    assert displays == [
        {"index": 0, "left": 0, "top": 0, "width": 2880,
         "height": 1800, "scale_x": 2.0, "scale_y": 2.0,
         "primary": True},
        {"index": 1, "left": 2880, "top": 0, "width": 2880,
         "height": 1800, "scale_x": 2.0, "scale_y": 2.0,
         "primary": False},
    ]


def test_list_displays_frameworks_absent(monkeypatch):
    _patch_frameworks(monkeypatch, None)
    backend = MacBackend()
    assert backend.list_displays() is None


def test_list_displays_single_screen(monkeypatch):
    main = _FakeScreen((0, 0, 1440, 900), 1.0)
    appkit = types.SimpleNamespace(
        NSScreen=_FakeNSScreen([main], main))
    _patch_frameworks(monkeypatch, _fake_frameworks(
        _FakeQuartz(scale=1.0), appkit))
    backend = MacBackend()
    assert backend.list_displays() == [
        {"index": 0, "left": 0, "top": 0, "width": 1440,
         "height": 900, "scale_x": 1.0, "scale_y": 1.0,
         "primary": True},
    ]


# ----------------------------------------------------------------------
# 4a — monitor table on darwin (monitors.read_table)
# ----------------------------------------------------------------------

def test_monitors_table_on_darwin(monkeypatch):
    backend = _mac_backend(monkeypatch)
    monkeypatch.setattr("core.platform.get_backend",
                        lambda: backend)
    table, note = _monitors.read_table()
    assert note == ""
    assert len(table) == 2
    # canonical_sort: primary first, then left.
    assert table[0]["monitor_id"] == "display 0"
    assert table[0]["primary"] is True
    assert table[0]["left"] == 0 and table[0]["width"] == 2880
    assert table[0]["scale_x"] == 2.0 and table[0]["scale_y"] == 2.0
    assert table[1]["monitor_id"] == "display 1"
    assert table[1]["primary"] is False
    assert table[1]["left"] == 2880 and table[1]["width"] == 2880
    assert table[1]["scale_x"] == 2.0
    # The click ladder's scale gate reads these: a Retina point
    # converts through them, it is never guessed. virtual_bounds
    # is inclusive (right == width - 1).
    assert _monitors.virtual_bounds(table) == (0, 0, 5759, 1799)


def test_monitors_table_darwin_no_displays(monkeypatch):
    stub = _StubDarwinBackend(displays=None, bounds=None)
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    table, note = _monitors.read_table()
    assert table == []
    assert "monitor list" in note


def test_monitors_table_still_empty_without_darwin_backend(monkeypatch):
    """A non-darwin serving backend keeps the old behaviour: no
    table, honest note — the darwin branch must not fire for
    Linux/Windows backends."""
    stub = types.SimpleNamespace(name="linux")
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    table, note = _monitors.read_table()
    assert table == []
    assert "monitor list" in note


# ----------------------------------------------------------------------
# 4a — capture owner on darwin (platform backend)
# ----------------------------------------------------------------------

def test_select_backend_darwin_uses_platform(monkeypatch):
    stub = _StubDarwinBackend()
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    backend = _sc._select_backend(None)
    assert backend.backend_name == "platform"


def test_select_backend_non_darwin_keeps_imagegrab(monkeypatch):
    stub = types.SimpleNamespace(name="linux")
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    backend = _sc._select_backend(None)
    assert backend.backend_name == "imagegrab"


def test_select_backend_darwin_after_non_darwin_reselects(monkeypatch):
    """M1 (F-3): the memoised auto-selection is keyed on the
    serving backend's name — an ImageGrab selection made while
    a non-darwin backend served must not hide a darwin backend
    that serves later. (This was the three test-order-only
    failures: the earlier non-darwin selection stuck.)"""
    stub_linux = types.SimpleNamespace(name="linux")
    monkeypatch.setattr("core.platform.get_backend", lambda: stub_linux)
    assert _sc._select_backend(None).backend_name == "imagegrab"
    monkeypatch.setattr(
        "core.platform.get_backend", lambda: _StubDarwinBackend())
    assert _sc._select_backend(None).backend_name == "platform"


def test_platform_outputs_from_displays():
    stub = _StubDarwinBackend(
        image=_two_display_image(), displays=_two_displays(),
        bounds=(0, 0, 5759, 1799))
    be = _sc._PlatformBackend(stub)
    assert be.outputs() == [
        {"index": 1, "x": 0, "y": 0, "width": 2880,
         "height": 1800, "primary": True},
        {"index": 2, "x": 2880, "y": 0, "width": 2880,
         "height": 1800, "primary": False},
    ]


def test_platform_outputs_fallback_to_virtual_bounds():
    stub = _StubDarwinBackend(
        image=Image.new("RGB", (100, 50), (1, 2, 3)),
        displays=None, bounds=(0, 0, 100, 50))
    be = _sc._PlatformBackend(stub)
    assert be.outputs() == [
        {"index": 1, "x": 0, "y": 0, "width": 100,
         "height": 50, "primary": True},
    ]


def test_platform_grab_virtual_single_monitor(monkeypatch):
    monkeypatch.setattr("core.capture_guard._windows_probe",
                        lambda: [])
    stub = _StubDarwinBackend(
        image=_two_display_image(), displays=_two_displays(),
        bounds=(0, 0, 5759, 1799))
    got = _sc.grab_virtual(backend=_sc._PlatformBackend(stub))
    assert got["ok"] is True
    assert got["backend"] == "platform"
    assert got["width"] == 5760 and got["height"] == 1800
    frame = _sc.frame_to_pil(got["frame"])
    # Left display is the dark colour, right display is green.
    assert frame.getpixel((10, 10)) == (10, 20, 30)
    assert frame.getpixel((3000, 10)) == (0, 200, 0)


def test_platform_grab_frame_crops_one_monitor():
    stub = _StubDarwinBackend(
        image=_two_display_image(), displays=_two_displays(),
        bounds=(0, 0, 5759, 1799))
    be = _sc._PlatformBackend(stub)
    arr = be.grab_frame(2, (0, 0, 2880, 1800))
    assert arr.shape == (1800, 2880, 3)
    assert tuple(arr[10, 10]) == (0, 200, 0)


def test_platform_grab_virtual_multi_monitor_uses_platform(
        monkeypatch):
    """A bbox spanning both displays goes through the platform
    backend, not ImageGrab — ImageGrab cannot tell a denied
    grab from a real one."""
    monkeypatch.setattr("core.capture_guard._windows_probe",
                        lambda: [])
    stub = _StubDarwinBackend(
        image=_two_display_image(), displays=_two_displays(),
        bounds=(0, 0, 5759, 1799))
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    got = _sc.grab_virtual()
    assert got["ok"] is True
    assert got["backend"] == "platform"
    assert got["region"] == (0, 0, 5760, 1800)
    assert got["width"] == 5760 and got["height"] == 1800


def test_platform_grab_denied_refuses_with_reason(monkeypatch):
    monkeypatch.setattr("core.capture_guard._windows_probe",
                        lambda: [])
    stub = _StubDarwinBackend(
        fail="Screen Recording is off for VYUK — grant it in "
             "System Settings → Privacy & Security → Screen Recording",
        displays=_two_displays(), bounds=(0, 0, 5759, 1799))
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    got = _sc.grab_virtual()
    assert got["ok"] is False
    assert got["backend"] == "platform"
    assert "Screen Recording" in got["reason"]
    # No frame, no pixels, no wallpaper: a failed grab is a
    # dict, never an array.
    assert "frame" not in got or got.get("frame") is None


def test_virtual_screen_bounds_darwin_from_displays(monkeypatch):
    stub = _StubDarwinBackend(displays=_two_displays(),
                              bounds=(0, 0, 5759, 1799))
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    assert _sc.virtual_screen_bounds() == (0, 0, 5760, 1800)


# ----------------------------------------------------------------------
# 4b — click execution on Mac
# ----------------------------------------------------------------------

def _window_entry(number, title, bounds=(10, 20, 100, 50), layer=0,
                  onscreen=True, pid=100, owner="Safari"):
    """One CGWindowListCopyWindowInfo entry (Phase 3b shape)."""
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


class _FakeQuartzWindows(_FakeQuartz):
    """Fake Quartz with a mutable window list."""

    def __init__(self, windows=None, **kw):
        super().__init__(**kw)
        self.windows = list(windows or [])
        self.kCGWindowListOptionOnScreenOnly = 1
        self.kCGNullWindowID = 0

    def CGWindowListCopyWindowInfo(self, option, window_id):
        return list(self.windows)


class _StubClickBackend(_StubDarwinBackend):
    """A scripted darwin backend for the click path: windows,
    focus, move/click, foreground title."""

    def __init__(self, *, rects=None, focus_receipt=None,
                 move_receipt="Moved cursor to (100, 100).",
                 click_receipt="Clicked at (100, 100) with the "
                               "left button.",
                 titles=None, **kw):
        super().__init__(**kw)
        self.rects = rects if rects is not None else [
            (7, "Safari", 0, 0, 2880, 1800)]
        self.focus_receipt = focus_receipt if focus_receipt is not None \
            else "Focused window: Safari"
        self.move_receipt = move_receipt
        self.click_receipt = click_receipt
        self.titles = titles if titles is not None else ["Safari"]
        self.moves = []
        self.clicks = []
        self.focus_calls = []

    def enum_window_rects(self):
        return list(self.rects)

    def window_control(self, action, title_substring=""):
        self.focus_calls.append((action, title_substring))
        return self.focus_receipt

    def move_cursor(self, x=None, y=None, **kw):
        self.moves.append((x, y))
        return self.move_receipt

    def click_cursor(self, button="left", count=1, **kw):
        self.clicks.append((button, count))
        return self.click_receipt

    def foreground_title(self):
        # The title changes after the first click when the test
        # wants the verify loop to see an effect.
        if self.clicks and len(self.titles) > 1:
            return self.titles[1]
        return self.titles[0]


def test_enum_window_rects_mac(monkeypatch):
    quartz = _FakeQuartzWindows(windows=[
        _window_entry(7, "Safari", bounds=(10, 20, 100, 50)),
        _window_entry(9, "TextEdit", bounds=(0, 0, 1440, 900)),
    ])
    _patch_frameworks(monkeypatch, _fake_frameworks(quartz, types.SimpleNamespace(
        NSScreen=_FakeNSScreen(
            [_FakeScreen((0, 0, 1440, 900), 2.0)],
            _FakeScreen((0, 0, 1440, 900), 2.0)))))
    backend = MacBackend()
    rects = backend.enum_window_rects()
    # (10, 20, 100, 50) points at scale 2.0, main 900pt high:
    # left 20, top (900-70)*2=1660, right 220, bottom (900-20)*2=1760.
    assert rects[0] == (7, "Safari", 20, 1660, 220, 1760)
    assert rects[1] == (9, "TextEdit", 0, 0, 2880, 1800)


def test_enum_window_rects_skips_untitled_layered_zero_size(monkeypatch):
    quartz = _FakeQuartzWindows(windows=[
        _window_entry(7, "Safari"),
        _window_entry(8, None),  # untitled: skipped
        _window_entry(9, "Dock", layer=25),  # system layer: skipped
        _window_entry(10, "Zero", bounds=(5, 5, 0, 50)),  # zero-size
    ])
    _patch_frameworks(monkeypatch, _fake_frameworks(quartz, types.SimpleNamespace(
        NSScreen=_FakeNSScreen(
            [_FakeScreen((0, 0, 1440, 900), 2.0)],
            _FakeScreen((0, 0, 1440, 900), 2.0)))))
    backend = MacBackend()
    assert backend.enum_window_rects() == [
        (7, "Safari", 20, 1660, 220, 1760)]


def test_enum_window_rects_frameworks_absent(monkeypatch):
    _patch_frameworks(monkeypatch, None)
    backend = MacBackend()
    assert backend.enum_window_rects() is None


def test_cursor_input_darwin_move_click(monkeypatch):
    from core.desktop import cursor_input as _ci

    stub = _StubClickBackend()
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    assert _ci._sendinput_move(100, 100) is True
    assert _ci._sendinput_click("left", 1) is True
    assert stub.moves == [(100, 100)]
    assert stub.clicks == [("left", 1)]
    assert _ci.last_backend_receipt().startswith("Clicked at (")


def test_cursor_input_darwin_untrusted_refuses(monkeypatch):
    from core.desktop import cursor_input as _ci

    stub = _StubClickBackend(
        move_receipt="Input isn't available on this macOS system "
                     "yet — grant Accessibility in System Settings "
                     "→ Privacy & Security → Accessibility.",
        click_receipt="Input isn't available on this macOS system "
                      "yet — grant Accessibility in System Settings "
                      "→ Privacy & Security → Accessibility.")
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    assert _ci._sendinput_move(100, 100) is False
    assert _ci._sendinput_click("left", 1) is False
    assert "Accessibility" in _ci.last_backend_receipt()


def test_cursor_input_non_darwin_unchanged(monkeypatch):
    from core.desktop import cursor_input as _ci
    from core.platform.linux import LinuxBackend

    monkeypatch.setattr("core.platform.get_backend",
                        lambda: LinuxBackend())
    assert _ci._sendinput_move(100, 100) is False
    assert _ci._sendinput_click("left", 1) is False


def test_bring_to_front_mac(monkeypatch):
    from core import click_anywhere_tool as _cat

    stub = _StubClickBackend()
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    attempted, ok, detail = _cat.bring_window_at_point_to_front(100, 100)
    assert (attempted, ok) == (True, True)
    assert detail["window"] == "Safari"
    assert detail["handle"] == 7
    assert stub.focus_calls == [("focus", "Safari")]


def test_bring_to_front_mac_occluded_refuses(monkeypatch):
    from core import click_anywhere_tool as _cat

    stub = _StubClickBackend(
        focus_receipt="Focus was refused: 'Safari' did not become "
                      "the foreground window — focus is still on "
                      "'TextEdit'.")
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    attempted, ok, detail = _cat.bring_window_at_point_to_front(100, 100)
    assert (attempted, ok) == (True, False)
    assert "refused" in detail["reason"]


def test_mac_focus_dead_window(monkeypatch):
    from core import click_anywhere_tool as _cat

    stub = _StubClickBackend(rects=[])
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    result = _cat._mac_focus_window(7)
    assert result == {"ok": False, "reason": "window_disappeared: "
                                              "the window no longer "
                                              "exists"}


def test_visible_click_mac(monkeypatch):
    from core import click_anywhere_tool as _cat

    stub = _StubClickBackend()
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    ok, detail = _cat.visible_click(100, 100)
    assert ok is True
    assert detail == {"point": (100, 100), "visible": True}


def test_visible_click_mac_failure_carries_receipt(monkeypatch):
    from core import click_anywhere_tool as _cat

    stub = _StubClickBackend(
        move_receipt="Mouse move stopped — the cursor position "
                     "could not be read mid-glide, so the move was "
                     "aborted rather than moving blind.")
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    ok, detail = _cat.visible_click(100, 100)
    assert ok is False
    assert "could not be moved to (100, 100)" in detail["reason"]
    assert "Mouse move stopped" in detail["reason"]


def test_visible_click_with_verify_mac_effect_seen(monkeypatch):
    from core import click_anywhere_tool as _cat

    stub = _StubClickBackend(
        displays=_two_displays(), bounds=(0, 0, 5759, 1799),
        titles=["Safari", "TextEdit"])
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    result = _cat._visible_click_with_verify(100, 100, route="desktop",
                                             target="TextEdit")
    assert result["ok"] is True
    assert result["status"] == "clicked"
    assert result["effect_seen"] is True
    assert result["point"] == (100, 100)
    assert len(stub.clicks) == 1  # no retry: the effect was seen


def test_visible_click_with_verify_mac_no_change_retries(monkeypatch):
    from core import click_anywhere_tool as _cat

    stub = _StubClickBackend(
        displays=_two_displays(), bounds=(0, 0, 5759, 1799),
        titles=["Safari"])
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    result = _cat._visible_click_with_verify(100, 100, route="desktop",
                                             target="Something")
    assert result["ok"] is True
    assert result["status"] == "clicked"
    assert result["effect_seen"] is False
    assert "nothing visibly changed after two tries" in result["report"]
    assert len(stub.clicks) == 2  # the retry ran


def test_visible_click_with_verify_mac_occluded_never_clicks(monkeypatch):
    from core import click_anywhere_tool as _cat

    stub = _StubClickBackend(
        displays=_two_displays(), bounds=(0, 0, 5759, 1799),
        focus_receipt="Focus was refused: 'Safari' did not become "
                      "the foreground window.")
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    result = _cat._visible_click_with_verify(100, 100, route="desktop",
                                             target="Something")
    assert result["ok"] is False
    assert result["rule"] == "bring-to-front-failed"
    assert stub.clicks == []  # occluded: no click was made


# ----------------------------------------------------------------------
# 4c — perception on Mac (AX tree as the uia_name source)
# ----------------------------------------------------------------------

def _safari_tree():
    """A Safari-like AX tree in the _common.py dict shape: rects
    are true pixels (Retina 2.0), names/types as the AX walk
    reports them."""
    return {
        "name": "Safari", "control_type": "Window",
        "rect": (0, 0, 2880, 1800), "enabled": True,
        "visible": True, "children": [
            {"name": "Back", "control_type": "Button",
             "rect": (20, 20, 120, 80), "enabled": True,
             "visible": True, "children": []},
            {"name": "Forward", "control_type": "Button",
             "rect": (140, 20, 240, 80), "enabled": True,
             "visible": True, "children": []},
            {"name": "Address", "control_type": "Edit",
             "rect": (300, 20, 1200, 80), "enabled": True,
             "visible": True, "children": []},
            {"name": "Welcome", "control_type": "Text",
             "rect": (20, 200, 600, 240), "enabled": True,
             "visible": True, "children": []},
            {"name": "", "control_type": "Button",
             "rect": (1300, 20, 1400, 80), "enabled": True,
             "visible": True, "children": []},
            {"name": "Save", "control_type": "Button",
             "rect": (1500, 20, 1600, 80), "enabled": False,
             "visible": True, "children": []},
            {"name": "Hidden", "control_type": "Button",
             "rect": (1700, 20, 1800, 80), "enabled": True,
             "visible": False, "children": []},
        ],
    }


class _StubMarksBackend(_StubDarwinBackend):
    """A scripted darwin backend for the perception path."""

    def __init__(self, *, tree=None, process="Safari", **kw):
        super().__init__(**kw)
        self._tree = tree if tree is not None else _safari_tree()
        self._process = process

    def uia_tree_dict(self, window_title=""):
        return self._tree

    def foreground_process_name(self):
        return self._process


def test_uia_tree_dict_mac_seam(monkeypatch):
    root = _safari_tree()
    backend = MacBackend(seams={"accessibility": {"tree": lambda t: root}})
    assert backend.uia_tree_dict("Safari") is root


def test_uia_tree_dict_mac_unreadable(monkeypatch):
    _patch_frameworks(monkeypatch, None)
    backend = MacBackend()
    assert backend.uia_tree_dict("Safari") is None


def test_enumerate_marks_mac_ax_tree(monkeypatch):
    from core.desktop import uia as _uia

    stub = _StubMarksBackend()
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    marks, note = _uia.enumerate_marks()
    assert note == ""
    assert [m["name"] for m in marks] == [
        "Back", "Forward", "Address",
        "Unnamed Button at (1350,50)"]
    assert [m["source"] for m in marks] == [
        "uia", "uia", "uia", "uia_unnamed"]
    assert marks[0] == {"id": 1, "name": "Back",
                        "control_type": "Button",
                        "rect": (20, 20, 120, 80), "source": "uia"}
    assert marks[2]["control_type"] == "Edit"
    assert marks[3]["layer"] == "unnamed"
    # The non-interactive Text, the disabled Save and the hidden
    # Hidden earn no mark: only usable, bounded, interactive
    # controls ground a click.
    assert all(m["name"] not in ("Welcome", "Save", "Hidden")
               for m in marks)


def test_enumerate_marks_mac_no_tree_falls_back(monkeypatch):
    """A darwin backend that serves NO tree dict (frameworks
    absent, grant missing, unreadable window) falls back to
    the legacy path — its note is the pre-Phase-4 answer, never
    a fabricated mark and never a new failure mode. This is
    also what saves the stubbed Windows walk from a leaked
    VYUK_PLATFORM=darwin in the same process."""
    from core.desktop import uia as _uia

    stub = _StubMarksBackend(tree=None)
    stub._tree = None
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    marks, note = _uia.enumerate_marks("Gone")
    assert marks == []
    assert "only works on Windows" in note


def test_enumerate_marks_mac_truncated_tree(monkeypatch):
    from core.desktop import uia as _uia

    root = _safari_tree()
    root["truncated"] = True
    stub = _StubMarksBackend(tree=root)
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    marks, note = _uia.enumerate_marks()
    assert len(marks) == 4
    assert "Partial tree" in note


def test_enumerate_marks_mac_denylisted_foreground(monkeypatch):
    from core.desktop import uia as _uia

    stub = _StubMarksBackend(process="1Password")
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    marks, note = _uia.enumerate_marks()
    assert marks == []
    assert "1Password" in note
    assert "denylist" in note


def test_control_list_snapshot_mac(monkeypatch):
    from core.desktop import uia as _uia

    stub = _StubMarksBackend()
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    snap = _uia.control_list_snapshot()
    assert snap["note"] == ""
    assert [c["name"] for c in snap["controls"]] == [
        "Back", "Forward", "Address",
        "Unnamed Button at (1350,50)"]


def test_input_guard_process_mac(monkeypatch):
    from core import input_guard as _ig

    stub = _StubMarksBackend(process="Safari")
    monkeypatch.setattr("core.platform.get_backend", lambda: stub)
    assert _ig._foreground_process_name() == "Safari"


def test_input_guard_process_non_darwin(monkeypatch):
    from core import input_guard as _ig
    from core.platform.linux import LinuxBackend

    monkeypatch.setattr("core.platform.get_backend",
                        lambda: LinuxBackend())
    assert _ig._foreground_process_name() is None


def test_enumerate_marks_linux_path_unchanged(monkeypatch):
    """Off darwin the marks walk keeps its old answer: the
    Windows-only message, no marks, no backend call."""
    from core.desktop import uia as _uia
    from core.platform.linux import LinuxBackend

    monkeypatch.setattr("core.platform.get_backend",
                        lambda: LinuxBackend())
    marks, note = _uia.enumerate_marks()
    assert marks == []
    assert "only works on Windows" in note


# ----------------------------------------------------------------------
# 4d — ladder glue + vision gate
# ----------------------------------------------------------------------

def _mac_desktop_snapshot():
    """A Safari-like desktop observation in pick_desktop's
    shape. Rects are TRUE PIXELS (Retina 2.0): the Back button
    is (10, 10, 60, 40) in points, (20, 20, 120, 80) here —
    the ladder must emit the pixel centre (70, 50), never the
    point centre (35, 25)."""
    return {
        "controls": [
            {"name": "Back", "type": "Button",
             "rect": (20, 20, 120, 80)},
            {"name": "Forward", "type": "Button",
             "rect": (140, 20, 240, 80)},
            {"name": "Address", "type": "Edit",
             "rect": (300, 20, 1200, 80)},
        ],
        "marks": [],
        "ocr_words": [],
    }


def test_pick_desktop_mac_retina_uia_name():
    from core.click_anywhere_tool import pick_desktop

    out = pick_desktop(_mac_desktop_snapshot(), "Back")
    assert out["status"] == "pick"
    assert out["rung"] == "uia_name"
    assert out["candidate"]["x"] == 70
    assert out["candidate"]["y"] == 50
    assert out["candidate"]["confidence"] == 0.95
    assert out["action_class"] == "navigation"


def test_pick_desktop_mac_partial_name():
    from core.click_anywhere_tool import pick_desktop

    out = pick_desktop(_mac_desktop_snapshot(), "Addr")
    assert out["status"] == "pick"
    assert out["rung"] == "uia_name"
    assert out["candidate"]["x"] == 750
    assert out["candidate"]["y"] == 50
    assert out["candidate"]["confidence"] == 0.8


def test_pick_desktop_mac_ambiguous_refuses_with_candidates(monkeypatch):
    """Duplicate names refuse with a candidate list and never
    guess — and vision never overrides an ambiguity refusal."""
    from core.click_anywhere_tool import pick_desktop

    snapshot = _mac_desktop_snapshot()
    snapshot["controls"] = [
        {"name": "Save", "type": "Button",
         "rect": (20, 20, 120, 80)},
        {"name": "Save", "type": "Button",
         "rect": (140, 20, 240, 80)},
    ]
    called = []
    out = pick_desktop(snapshot, "Save",
                       vision_fn=lambda t: called.append(t) or {
                           "status": "pick", "rung": "vision",
                           "candidate": {"x": 1, "y": 1,
                                         "confidence": 0.75,
                                         "label": "Save",
                                         "name": "Save", "role": ""}})
    assert out["status"] == "refuse"
    assert out["rule"] == "ambiguous-tier"
    assert out["candidates"] == ["Save", "Save"]
    assert called == []


def test_pick_desktop_mac_ocr_single():
    from core.click_anywhere_tool import pick_desktop

    snapshot = _mac_desktop_snapshot()
    snapshot["controls"] = []
    snapshot["ocr_words"] = [
        {"text": "Submit",
         "box": {"left": 1000, "top": 400, "right": 1200,
                 "bottom": 460}}]
    out = pick_desktop(snapshot, "Submit")
    assert out["status"] == "pick"
    assert out["rung"] == "ocr"
    assert out["candidate"]["x"] == 1100
    assert out["candidate"]["y"] == 430
    assert out["candidate"]["confidence"] == 0.7


def test_pick_desktop_mac_ladder_order_uia_over_ocr():
    """Rung order beats confidence alone: a UIA exact match
    (0.95) wins over an OCR hit for the same words (0.7)."""
    from core.click_anywhere_tool import pick_desktop

    snapshot = _mac_desktop_snapshot()
    snapshot["ocr_words"] = [
        {"text": "Back",
         "box": {"left": 2000, "top": 1000, "right": 2200,
                 "bottom": 1060}}]
    out = pick_desktop(snapshot, "Back")
    assert out["status"] == "pick"
    assert out["rung"] == "uia_name"
    assert (out["candidate"]["x"], out["candidate"]["y"]) == (70, 50)


def test_pick_desktop_mac_raw_never_picks_outright():
    """The raw rung never picks outright, however confident —
    it asks first, with the raw-coordinate announcement."""
    from core.click_anywhere_tool import click_ladder_pick

    out = click_ladder_pick([{
        "rung": "raw", "x": 100, "y": 200, "confidence": 0.99,
        "label": "a raw point"}])
    assert out["status"] == "ask"
    assert out["rung"] == "raw"
    assert "raw coordinate" in out["announce"]


def test_pick_desktop_mac_low_confidence_refuses():
    """Below 0.5 on every rung the ladder refuses (M-23 pause),
    it does not click on a guess."""
    from core.click_anywhere_tool import click_ladder_pick

    out = click_ladder_pick([{
        "rung": "uia_name", "x": 100, "y": 200, "confidence": 0.4,
        "label": "a weak match"}])
    assert out["status"] == "refuse"
    assert out["rule"] == "M-23-ladder-failure"


def test_capture_grounding_shot_denylist_blocks_before_capture(monkeypatch):
    """The denylist gate runs before any capture — including
    before a capture_fn seam: a sensitive foreground means no
    pixels are taken at all."""
    from core.click_anywhere_tool import capture_grounding_shot

    reason = ("capture refused — the foreground window belongs "
              "to '1Password', which is on the sensitive-window "
              "denylist")
    monkeypatch.setattr(
        "core.capture_guard.foreground_capture_block",
        lambda: reason)
    called = []
    shot = capture_grounding_shot(
        capture_fn=lambda: called.append(True) or
        (b"jpeg", 10, 10, (0, 0, 10, 10)))
    assert shot == (None, reason)
    assert called == []


def test_capture_grounding_shot_denylist_mac_process(monkeypatch):
    """The same gate through the Mac-shaped probe: a darwin
    backend whose foreground process is 1Password blocks the
    real capture path (no capture_fn at all) — the chain is
    backend process -> input_guard -> capture_guard -> gate."""
    from core.click_anywhere_tool import capture_grounding_shot

    class _StubDenyBackend(_StubMarksBackend):
        def __init__(self, **kw):
            super().__init__(process="1Password", **kw)

        def foreground_title(self):
            return "1Password"

    monkeypatch.setattr("core.platform.get_backend",
                        lambda: _StubDenyBackend())
    shot = capture_grounding_shot()
    assert shot[0] is None
    assert "1Password" in shot[1]
    assert "denylist" in shot[1]


def test_capture_grounding_shot_clean_foreground_captures(monkeypatch):
    """An unknown foreground is NOT blocked: the guard returns
    None and the capture runs."""
    from core.click_anywhere_tool import capture_grounding_shot

    monkeypatch.setattr(
        "core.capture_guard.foreground_capture_block",
        lambda: None)
    called = []
    shot = capture_grounding_shot(
        capture_fn=lambda: called.append(True) or
        (b"jpeg", 10, 10, (0, 0, 10, 10)))
    assert shot == (b"jpeg", 10, 10, (0, 0, 10, 10))
    assert called == [True]


def test_vision_ground_pick_signed_out_captures_nothing():
    """Signed-out / local-only gets NO vision grounding: the
    sign-in gate fires before any screenshot, so capture_fn is
    never called and nothing is sent."""
    from core.click_anywhere_tool import vision_ground_pick

    called = []
    out = vision_ground_pick(
        "the close button",
        capture_fn=lambda: called.append(True) or
        (b"jpeg", 10, 10, (0, 0, 10, 10)),
        signed_in_fn=lambda: False)
    assert out["status"] == "unavailable"
    assert "not signed in" in out["reason"]
    assert called == []


def test_vision_ground_pick_mac_norm1000_to_pixels(monkeypatch):
    """A signed-in vision pick maps the Gemini norm1000 point
    through the Mac monitor table to true pixels: norm (500,
    250) on the 5760x1800 virtual desktop lands at (2880, 450)."""
    from core.click_anywhere_tool import vision_ground_pick

    backend = _mac_backend(monkeypatch)
    monkeypatch.setattr("core.platform.get_backend",
                        lambda: backend)
    monkeypatch.setattr(
        "core.capture_guard.foreground_capture_block",
        lambda: None)
    out = vision_ground_pick(
        "the close button",
        capture_fn=lambda: (b"jpeg", 5760, 1800,
                            (0, 0, 5760, 1800)),
        call_fn=lambda _b, _t: ({"x": 500, "y": 250}, None),
        signed_in_fn=lambda: True)
    assert out["status"] == "pick"
    assert out["rung"] == "vision"
    assert (out["candidate"]["x"], out["candidate"]["y"]) == (2880, 450)
    assert out["candidate"]["confidence"] == 0.75
