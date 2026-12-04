"""Mac Phase 3a — screenshot (tests/test_mac_phase3_screenshot.py).

Covers what Phase 3a wired, headless, on Linux with faked pyobjc
frameworks injected into ``MacNative`` — no real Mac exists
(D-MAC-6), so a live Mac run of the grab, the denial probe, the
Retina conversion and the frozen .app stays UNVERIFIED; these
tests prove the seam's SHAPE: the right geometry, the honest
denial, the real foreground crop, and the import safety.

Hermetic by construction: the fake frameworks are plain
namespaces (no ``sys.modules`` patching of real modules, no
filesystem, no network); the backend-level tests monkeypatch
``MacNative._load_frameworks`` so ``MacBackend``'s lazy provider
sees the fakes. The one subprocess test blocks Quartz/AppKit
imports the way Phase 1 blocked win32.
"""

import io
import os
import sys
import textwrap
import types

import pytest
from PIL import Image

from core.macos_permissions import screen_recording_denied_hint
from core.platform._macos_native import (
    MacNative,
    ScreenRecordingDeniedError,
    ax_window_bounds_to_pixels,
    display_bounds_union,
    pixels_rect_to_quartz,
    points_to_pixels,
    quartz_bounds_union_to_virtual_pixels,
    quartz_rect_to_pixels,
    _rawmode_for_bitmap_info,
)
from core.platform.macos import MacBackend


# ----------------------------------------------------------------------
# Fake pyobjc frameworks
# ----------------------------------------------------------------------

def _bgra_bytes(width, height):
    """Deterministic BGRA bytes: pixel (x, y) -> B=x*10, G=y*10,
    R=128, A=255 (mod 256). The PIL image built from them has
    pixel (x, y) == (128, y*10, x*10, 255)."""
    raw = bytearray()
    for y in range(height):
        for x in range(width):
            raw += bytes([(x * 10) % 256, (y * 10) % 256, 128, 255])
    return bytes(raw)


class _FakeCGImage:
    """A stand-in CGImage: width/height/raw bytes + the layout
    accessors ``_cgimage_to_pil`` reads."""

    def __init__(self, width, height, raw, bits=32,
                 bytes_per_row=None, bitmap_info=0x2002):
        self.width = width
        self.height = height
        self.raw = raw
        self.bits = bits
        self.bytes_per_row = (bytes_per_row if bytes_per_row is not None
                              else width * 4)
        self.bitmap_info = bitmap_info


class _FakeQuartz:
    """A fake Quartz module: the calls ``MacNative`` makes, with
    controllable grant / display / window list / scale. The image
    ``CGWindowListCreateImage`` returns is sized from the rect it
    is given (points x scale), mirroring the real contract that a
    rect in points yields rect x scale pixels."""

    def __init__(self, *, granted=True, main_bounds=(0, 0, 8, 6),
                 scale=1.0, windows=None, preflight=True):
        self.granted = granted
        self.main_bounds = main_bounds
        self.scale = scale
        self.windows = windows
        self.calls = []
        self.kCGWindowListOptionOnScreenOnly = 1
        self.kCGWindowListOptionIncludingWindow = 8
        self.kCGNullWindowID = 0
        self.kCGWindowImageDefault = 0
        self.CGRectInfinite = ("INFINITE",)
        if preflight:
            # Instance attribute on purpose: the missing-preflight
            # case (preflight=False) must leave the attribute
            # genuinely absent, the way a Quartz without the
            # symbol would.
            self.CGPreflightScreenCaptureAccess = lambda: self.granted

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, display_id):
        return self.main_bounds

    def CGDisplayPixelsWide(self, display_id):
        return int(round(self.main_bounds[2] * self.scale))

    def CGDisplayPixelsHigh(self, display_id):
        return int(round(self.main_bounds[3] * self.scale))

    def CGRectMake(self, x, y, w, h):
        return (x, y, w, h)

    def CGWindowListCopyWindowInfo(self, option, window_id):
        return list(self.windows or [])

    def CGWindowListCreateImage(self, rect, option, window_id,
                                image_option):
        self.calls.append(("CGWindowListCreateImage", rect, option,
                           window_id, image_option))
        if rect == self.CGRectInfinite:
            w = int(round(self.main_bounds[2] * self.scale))
            h = int(round(self.main_bounds[3] * self.scale))
        else:
            _x, _y, w, h = rect
            w = int(round(w * self.scale))
            h = int(round(h * self.scale))
        return _FakeCGImage(w, h, _bgra_bytes(w, h))

    def CGImageGetWidth(self, image):
        return image.width

    def CGImageGetHeight(self, image):
        return image.height

    def CGImageGetBitsPerPixel(self, image):
        return image.bits

    def CGImageGetBytesPerRow(self, image):
        return image.bytes_per_row

    def CGImageGetBitmapInfo(self, image):
        return image.bitmap_info

    def CGImageGetDataProvider(self, image):
        return image

    def CGDataProviderCopyData(self, provider):
        return provider.raw


def _fake_frameworks(quartz, appkit=None):
    return types.SimpleNamespace(
        Quartz=quartz, AppKit=appkit, ApplicationServices=None)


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


def _fake_appkit(screens, main):
    return types.SimpleNamespace(
        NSScreen=_FakeNSScreen(screens, main))


def _patch_frameworks(monkeypatch, frameworks):
    """Make every MacNative load the given fake frameworks."""
    monkeypatch.setattr(
        MacNative, "_load_frameworks",
        lambda self: (frameworks, ""))


def _frontmost_window(number=42, bounds=None, layer=0):
    return {
        "kCGWindowNumber": number,
        "kCGWindowLayer": layer,
        "kCGWindowIsOnscreen": True,
        "kCGWindowBounds": bounds if bounds is not None else
        {"X": 2, "Y": 1, "Width": 4, "Height": 3},
    }


# ----------------------------------------------------------------------
# Pure geometry helpers
# ----------------------------------------------------------------------

def test_points_to_pixels_scales():
    assert points_to_pixels(100, 1.0) == 100
    assert points_to_pixels(100, 2.0) == 200
    assert points_to_pixels(7, 2.0) == 14
    assert points_to_pixels(0.5, 2.0) == 1
    assert points_to_pixels(1440, 2.0) == 2880


def test_quartz_rect_flip_y_scale_1():
    """AX/Quartz (10, 20, 100, 50) points on a 900pt-high main
    display -> top-left pixels (10, 830, 110, 880)."""
    assert quartz_rect_to_pixels((10, 20, 100, 50), 900, 1.0) == \
        (10, 830, 110, 880)


def test_quartz_rect_flip_y_retina():
    """Same rect at scale 2.0 (Retina): every coordinate doubles."""
    assert quartz_rect_to_pixels((10, 20, 100, 50), 900, 2.0) == \
        (20, 1660, 220, 1760)


def test_quartz_rect_nested_pyobjc_shape():
    """pyobjc may hand a rect over as ((x, y), (w, h)) — the same
    conversion must come out."""
    assert quartz_rect_to_pixels(((10, 20), (100, 50)), 900, 1.0) == \
        (10, 830, 110, 880)


def test_pixels_rect_to_quartz_round_trip():
    rect_px = (20, 1660, 220, 1760)
    qrect = pixels_rect_to_quartz(rect_px, 900, 2.0)
    assert qrect == (10.0, 20.0, 100.0, 50.0)
    assert quartz_rect_to_pixels(qrect, 900, 2.0) == rect_px


def test_ax_window_bounds_dict_shape():
    """The CGWindowBounds dict shape (X/Y/Width/Height) converts
    like the tuple shape."""
    bounds = {"X": 100, "Y": 800, "Width": 200, "Height": 100}
    assert ax_window_bounds_to_pixels(bounds, 900, 1.0) == \
        (100, 0, 300, 100)


def test_display_bounds_union_multi_display():
    assert display_bounds_union(
        [(0, 0, 1440, 900), (-1440, 100, 1440, 900)]) == \
        (-1440, 0, 1440, 1000)
    assert display_bounds_union([]) is None
    assert display_bounds_union([((0, 0), (1440, 900))]) == \
        (0, 0, 1440, 900)


def test_virtual_bounds_union_pixels():
    single = [(0, 0, 1440, 900)]
    assert quartz_bounds_union_to_virtual_pixels(single, 900, 1.0) == \
        (0, 0, 1439, 899)
    side_by_side = [(0, 0, 1440, 900), (1440, 0, 1440, 900)]
    assert quartz_bounds_union_to_virtual_pixels(
        side_by_side, 900, 1.0) == (0, 0, 2879, 899)
    left_of_main = [(-1440, 0, 1440, 900), (0, 0, 1440, 900)]
    assert quartz_bounds_union_to_virtual_pixels(
        left_of_main, 900, 1.0) == (-1440, 0, 1439, 899)
    assert quartz_bounds_union_to_virtual_pixels(single, 900, 2.0) == \
        (0, 0, 2879, 1799)
    assert quartz_bounds_union_to_virtual_pixels([], 900, 1.0) is None


def test_rawmode_for_bitmap_info():
    """The BGRA default is the CGWindowListCreateImage layout;
    the other three orders read off the bitmap-info halves."""
    assert _rawmode_for_bitmap_info(0x2002) == "BGRA"  # little + first
    assert _rawmode_for_bitmap_info(0x2001) == "ABGR"  # little + last
    assert _rawmode_for_bitmap_info(0x4002) == "ARGB"  # big + first
    assert _rawmode_for_bitmap_info(0x4001) == "RGBA"  # big + last
    assert _rawmode_for_bitmap_info(None) == "BGRA"


def test_fence_point_unknown_bounds_passes_through():
    """The bounds fence with unknown bounds (no seam, no native
    frameworks on Linux) passes the point through untouched."""
    backend = MacBackend()
    assert backend.fence_point(5000, -5) == (5000, -5)
    assert backend.fence_point("a", "b") == ("a", "b")


# ----------------------------------------------------------------------
# Denial
# ----------------------------------------------------------------------

def test_grab_denied_raises_and_takes_no_frame():
    """A denied grant raises with the Settings path and never
    takes a frame — CGWindowListCreateImage is not even called."""
    quartz = _FakeQuartz(granted=False)
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    with pytest.raises(ScreenRecordingDeniedError) as excinfo:
        provider.grab(full_screen=True)
    message = str(excinfo.value)
    assert "Screen Recording" in message
    assert "System Settings" in message
    assert "Privacy & Security" in message
    assert "Screen Recording" in message
    assert "VYUK" in message
    assert quartz.calls == []


def test_capture_screen_denied_raises_honest_sentence(monkeypatch):
    quartz = _FakeQuartz(granted=False)
    _patch_frameworks(monkeypatch, _fake_frameworks(quartz))
    backend = MacBackend()
    with pytest.raises(RuntimeError, match="Screen Recording"):
        backend.capture_screen()
    shot = backend.take_screenshot()
    assert shot.startswith("Could not capture a screenshot:")
    assert "Screen Recording" in shot
    assert "System Settings" in shot


def test_preflight_missing_refuses_rather_than_guessing(monkeypatch):
    """No preflight symbol at all: the grab refuses (it cannot
    tell a denial from a grant) instead of risking a wallpaper
    frame."""
    quartz = _FakeQuartz(preflight=False)
    assert not hasattr(quartz, "CGPreflightScreenCaptureAccess")
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    with pytest.raises(RuntimeError,
                       match="denial detection is unavailable"):
        provider.grab(full_screen=True)
    assert quartz.calls == []


def test_screen_recording_denied_hint_names_settings_path():
    hint = screen_recording_denied_hint("darwin")
    assert hint == (
        "macOS has Screen Recording off for VYUK, so the screen "
        "cannot be read — open System Settings → Privacy & Security → "
        "Screen Recording and turn on VYUK.")
    assert screen_recording_denied_hint("win32") is None
    assert screen_recording_denied_hint("linux") is None


# ----------------------------------------------------------------------
# Granted grabs
# ----------------------------------------------------------------------

def test_grab_full_screen_granted():
    quartz = _FakeQuartz(granted=True)
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    image = provider.grab(full_screen=True)
    assert isinstance(image, Image.Image)
    assert image.mode == "RGBA"
    assert image.size == (8, 6)
    assert image.getpixel((0, 0)) == (128, 0, 0, 255)
    assert image.getpixel((1, 2)) == (128, 20, 10, 255)
    assert len(quartz.calls) == 1
    _name, rect, option, window_id, _img = quartz.calls[0]
    assert rect == quartz.CGRectInfinite
    assert option == quartz.kCGWindowListOptionOnScreenOnly
    assert window_id == quartz.kCGNullWindowID
    info = provider.last_grab_info()
    assert info["cropped"] is False
    assert info["full_screen"] is True
    assert (info["image_width"], info["image_height"]) == (8, 6)


def test_grab_foreground_crop_is_real():
    """The foreground crop is a real single-window capture: the
    rect comes from CGWindowListCopyWindowInfo and the grab uses
    IncludingWindow + that window's ID — not a full grab
    relabelled as a crop."""
    quartz = _FakeQuartz(granted=True, windows=[_frontmost_window()])
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    image = provider.grab(full_screen=False)
    assert image.size == (4, 3)
    assert image.getpixel((0, 0)) == (128, 0, 0, 255)
    assert len(quartz.calls) == 1
    _name, rect, option, window_id, _img = quartz.calls[0]
    assert rect == (2, 1, 4, 3)  # the window's bounds, in points
    assert option == (quartz.kCGWindowListOptionOnScreenOnly
                      | quartz.kCGWindowListOptionIncludingWindow)
    assert window_id == 42
    info = provider.last_grab_info()
    assert info["cropped"] is True
    assert (info["crop_left"], info["crop_top"],
            info["crop_width"], info["crop_height"]) == (2, 2, 4, 3)


def test_grab_foreground_crop_retina():
    """Retina: the window's points rect (1, 0, 2, 2) on a 3pt-high
    main display at scale 2.0 -> a 4x4-pixel image at (2, 2)."""
    quartz = _FakeQuartz(
        granted=True, main_bounds=(0, 0, 4, 3), scale=2.0,
        windows=[_frontmost_window(
            bounds={"X": 1, "Y": 0, "Width": 2, "Height": 2})])
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    image = provider.grab(full_screen=False)
    assert image.size == (4, 4)
    info = provider.last_grab_info()
    assert (info["crop_left"], info["crop_top"],
            info["crop_width"], info["crop_height"]) == (2, 2, 4, 4)
    assert provider.screen_size() == (8, 6)
    assert provider.foreground_window_rect_pixels() == (2, 2, 6, 6)


def test_grab_skips_nonzero_layer_windows():
    """The frontmost entry is a layer-25 system window (menu bar
    class): the grab skips it for the first layer-0 window."""
    windows = [
        _frontmost_window(number=7, bounds={"X": 0, "Y": 5,
                                            "Width": 8, "Height": 1},
                          layer=25),
        _frontmost_window(number=42),
    ]
    quartz = _FakeQuartz(granted=True, windows=windows)
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    image = provider.grab(full_screen=False)
    assert image.size == (4, 3)
    assert quartz.calls[0][3] == 42


def test_grab_no_foreground_falls_back_fullscreen():
    """No foreground rect can be determined: full-screen grab,
    cropped=False — never a full grab relabelled as a crop."""
    quartz = _FakeQuartz(granted=True, windows=[])
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    image = provider.grab(full_screen=False)
    assert image.size == (8, 6)
    assert provider.last_grab_info()["cropped"] is False
    assert quartz.calls[0][1] == quartz.CGRectInfinite
    assert provider.foreground_window_rect_pixels() is None


def test_grab_explicit_pixel_rect():
    """The seam path passes an explicit top-left pixel rect: it is
    converted back to Quartz points and captured on-screen-only."""
    quartz = _FakeQuartz(granted=True, windows=[])
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    image = provider.grab(full_screen=False, rect=(2, 2, 6, 5))
    assert image.size == (4, 3)
    _name, rect, option, window_id, _img = quartz.calls[0]
    assert rect == (2.0, 1.0, 4.0, 3.0)
    assert option == quartz.kCGWindowListOptionOnScreenOnly
    assert window_id == quartz.kCGNullWindowID
    assert provider.last_grab_info()["cropped"] is True


def test_grab_frameworks_absent_returns_none():
    """No pyobjc at all: the seam returns None (unavailable, not
    denied) and the backend keeps the Phase 2 refusal."""
    provider = MacNative()  # Linux here: no Quartz to load
    assert provider.frameworks_available()[0] is False
    assert provider.grab(full_screen=True) is None
    assert provider.screen_size() is None
    assert provider.virtual_bounds() is None
    assert provider.foreground_window_rect_pixels() is None
    assert MacBackend()._os_grab() == (False, None)


def test_grab_injected_frameworks_without_quartz_returns_none():
    provider = MacNative(frameworks=types.SimpleNamespace(
        Quartz=None, AppKit=None, ApplicationServices=None))
    assert provider.frameworks_available()[0] is False
    assert provider.grab(full_screen=True) is None


# ----------------------------------------------------------------------
# Backend geometry: the meta must match the image
# ----------------------------------------------------------------------

def test_capture_native_image_geometry_meta_matches(monkeypatch):
    """capture_native_image on a MacBackend whose lazy provider
    sees the fakes: the image is the 4x3 foreground crop and the
    meta says so — screen 8x6, cropped at (2, 2), 4x3."""
    quartz = _FakeQuartz(granted=True, windows=[_frontmost_window()])
    _patch_frameworks(monkeypatch, _fake_frameworks(quartz))
    backend = MacBackend()
    image, meta = backend.capture_native_image()
    assert image.size == (4, 3)
    assert meta == {
        "screen_width": 8, "screen_height": 6,
        "image_width": 4, "image_height": 3,
        "cropped": True, "crop_left": 2, "crop_top": 2,
        "crop_width": 4, "crop_height": 3,
    }
    data, mime = backend.capture_screen()
    assert mime == "image/jpeg"
    assert data[:2] == b"\xff\xd8"
    info = backend.last_capture_info()
    assert info["cropped"] is True
    assert (info["crop_left"], info["crop_top"],
            info["crop_width"], info["crop_height"]) == (2, 2, 4, 3)
    line = backend.capture_geometry_line()
    assert "Screen is 8x6; this image is 4x3" in line
    assert "foreground window at (2, 2), 4x3" in line


def test_capture_native_image_full_screen_meta(monkeypatch):
    quartz = _FakeQuartz(granted=True, windows=[_frontmost_window()])
    _patch_frameworks(monkeypatch, _fake_frameworks(quartz))
    backend = MacBackend()
    image, meta = backend.capture_native_image(full_screen=True)
    assert image.size == (8, 6)
    assert meta["cropped"] is False
    assert (meta["screen_width"], meta["screen_height"]) == (8, 6)


def test_screen_size_and_virtual_bounds_via_provider(monkeypatch):
    main = _FakeScreen((0, 0, 1440, 900), 1.0)
    second = _FakeScreen((1440, 0, 1440, 900), 1.0)
    appkit = _fake_appkit([main, second], main)
    quartz = _FakeQuartz(granted=True,
                         main_bounds=(0, 0, 1440, 900), scale=1.0)
    _patch_frameworks(monkeypatch,
                      _fake_frameworks(quartz, appkit=appkit))
    backend = MacBackend()
    assert backend.screen_size() == (1440, 900)
    assert backend.virtual_bounds() == (0, 0, 2879, 899)
    assert backend.virtual_screen_bounds() == (0, 0, 2880, 900)


def test_seam_injected_provider_wins_and_os_path_stays_lazy():
    """A provider injected as the screenshot seam serves the grab
    (and its foreground rect feeds the meta) while the backend's
    own lazy native provider is never even built — seams win."""
    quartz = _FakeQuartz(granted=True, windows=[_frontmost_window()])
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    backend = MacBackend(seams={"screenshot": provider})
    image, meta = backend.capture_native_image()
    assert image.size == (4, 3)
    assert meta["cropped"] is True
    assert (meta["crop_left"], meta["crop_top"]) == (2, 2)
    assert backend._mac_native is None  # the _os path never ran


def test_seam_image_beats_native_image(monkeypatch):
    """An injected seam's image is the one served, even when the
    native frameworks are available underneath."""
    quartz = _FakeQuartz(granted=True, windows=[_frontmost_window()])
    _patch_frameworks(monkeypatch, _fake_frameworks(quartz))
    seam_image = Image.new("RGB", (1, 1), (255, 0, 0))
    seam = types.SimpleNamespace(
        grab=lambda full_screen, rect: seam_image,
        screen_size=lambda: (8, 6),
        virtual_bounds=lambda: (0, 0, 7, 5),
    )
    backend = MacBackend(seams={"screenshot": seam})
    image, meta = backend.capture_native_image()
    assert image.size == (1, 1)


# ----------------------------------------------------------------------
# CGImage conversion fallback
# ----------------------------------------------------------------------

def _tiff_appkit(image):
    """A fake AppKit whose NSBitmapImageRep round-trips through a
    real TIFF byte string."""
    buf = io.BytesIO()
    image.save(buf, format="TIFF")
    tiff_bytes = buf.getvalue()

    class _Rep:
        def TIFFRepresentation(self):
            return tiff_bytes

    class _BitmapRep:
        def alloc(self):
            return self

        def initWithCGImage_(self, cgimage):
            return _Rep()

    return types.SimpleNamespace(NSScreen=None,
                                 NSBitmapImageRep=_BitmapRep())


class _NoProviderQuartz(_FakeQuartz):
    """Quartz whose data-provider path fails: forces the AppKit
    fallback (or the honest failure when AppKit is absent)."""

    def CGImageGetDataProvider(self, image):
        raise RuntimeError("no data provider")


def test_cgimage_conversion_falls_back_to_appkit_tiff():
    expected = Image.new("RGB", (2, 2), (9, 8, 7))
    quartz = _NoProviderQuartz(granted=True)
    provider = MacNative(frameworks=_fake_frameworks(
        quartz, appkit=_tiff_appkit(expected)))
    image = provider.grab(full_screen=True)
    assert image.size == (2, 2)
    assert image.convert("RGB").getpixel((0, 0)) == (9, 8, 7)


def test_cgimage_conversion_fails_honestly_without_appkit():
    quartz = _NoProviderQuartz(granted=True)
    provider = MacNative(frameworks=_fake_frameworks(quartz))
    with pytest.raises(RuntimeError, match="could not be read"):
        provider.grab(full_screen=True)


# ----------------------------------------------------------------------
# Import safety
# ----------------------------------------------------------------------

def test_import_safe_without_pyobjc():
    """Importing the module and building a MacBackend works on
    Linux with no pyobjc installed — and no Quartz/AppKit import
    is attempted at import time."""
    import core.platform._macos_native as native_module

    assert native_module is not None
    assert "Quartz" not in sys.modules
    assert "AppKit" not in sys.modules
    assert "ApplicationServices" not in sys.modules
    assert MacBackend()._os_grab() == (False, None)
    with pytest.raises(RuntimeError, match="isn't available"):
        MacBackend().capture_screen()


_BLOCKER_PRELUDE = textwrap.dedent(
    """
    import sys
    _BLOCKED = ("Quartz", "AppKit", "ApplicationServices", "pyobjc")
    class _MacBlocker:
        def find_spec(self, fullname, path=None, target=None):
            if fullname.split(".")[0] in _BLOCKED:
                raise ModuleNotFoundError(
                    "blocked for Mac Phase 3a test: " + fullname,
                    name=fullname)
            return None
    sys.meta_path.insert(0, _MacBlocker())
    """
)


def _run_python(code, timeout=120):
    import subprocess

    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    repo_root = os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root, env=env, capture_output=True, text=True,
        timeout=timeout)


def test_import_with_frameworks_blocked_subprocess():
    """Even with every pyobjc import made to fail, the backend
    module imports and the grab keeps the Phase 2 refusal."""
    code = _BLOCKER_PRELUDE + (
        "from core.platform.macos import MacBackend\n"
        "assert MacBackend()._os_grab() == (False, None)\n"
        "print('OK')\n"
    )
    proc = _run_python(code)
    assert proc.returncode == 0, \
        "import failed with pyobjc blocked:\n" + proc.stderr[-3000:]
    assert "OK" in proc.stdout
