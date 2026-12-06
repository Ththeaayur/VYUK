"""Mac-native seams for the EXPERIMENTAL macOS backend (Mac Phase 3a).

``MacNative`` is the pyobjc seam provider behind the screenshot area
of :class:`core.platform.macos.MacBackend`, and the home of the pure
Retina geometry helpers the later Phase 3 sub-phases (windows,
accessibility, input) reuse. It is the foundation those sub-phases
extend — 3b adds the windows seam on top of the foreground-window
resolution here, 3c the accessibility seam, 3d the input seam.

Two layers, kept apart on purpose:

* Pure geometry (module-level functions, no Mac needed). The
  AX/Quartz layer speaks **points** with a bottom-left origin; the
  image layer speaks **pixels** with a top-left origin. Every
  conversion goes through these helpers so the true-pixels contract
  (``core/platform/PORTING.md``) holds on Retina: a point is
  ``scale`` pixels, where ``scale`` is the main display's backing
  scale factor (1.0 non-Retina, 2.0 Retina). Multi-display with
  mixed scales is approximated with the main display's scale —
  see ``_main_scale``; per-display scales are a known limitation,
  UNVERIFIED on a real Mac.
* The live seam (``MacNative``). All pyobjc imports are lazy, inside
  ``_load_frameworks``, via ``importlib`` — module import succeeds
  headless on Linux/Windows with no Mac libraries installed, and a
  missing pyobjc is reported as unavailable, never raised at import
  time. Tests inject fake frameworks through the ``frameworks``
  constructor argument (a namespace/object with ``Quartz`` /
  ``AppKit`` / ``ApplicationServices`` attributes); the real load
  builds the same shape from the real ``Quartz`` / ``AppKit``
  modules (``ApplicationServices`` is loaded best-effort for 3b/3c
  and may be ``None``).

Denial is checked FIRST, before any frame is taken, with the
no-prompt preflight ``CGPreflightScreenCaptureAccess`` — the same
probe ``core/macos_permissions.py`` uses through ctypes for the
doctor inventory, here through pyobjc Quartz (the prompting
``CGRequestScreenCaptureAccess`` variant is never called). A denied
grant raises :class:`ScreenRecordingDeniedError` carrying the exact
Settings path (``core.macos_permissions.screen_recording_denied_hint``),
and no frame is ever returned — a denied grant yields a
wallpaper-only image on modern macOS, so a silent fallback would
ship the desktop background as the screen. When denial cannot even
be probed (the preflight symbol is missing, or the probe itself
fails) the grab raises ``RuntimeError`` instead of proceeding blind,
for the same reason. When the frameworks are absent altogether the
seam returns ``None`` (unavailable, not denied) and the backend
keeps the Phase 2 refusal behaviour.

Capture itself is ``CGWindowListCreateImage`` (Quartz): full-screen
is ``CGRectInfinite`` with ``kCGWindowListOptionOnScreenOnly``; a
foreground crop is the real thing — the frontmost window's rect
resolved through ``CGWindowListCopyWindowInfo`` (first layer-0
on-screen entry, front-to-back order) and captured with
``kCGWindowListOptionIncludingWindow`` and that window's ID, never
a full grab relabelled as a crop. When no foreground rect can be
determined the grab falls back to full-screen and records
``cropped=False``. If a caller passes an explicit pixel rect (the
seam path: the mixin passes ``foreground_window_rect()``), that
rect is converted back to Quartz points and captured with
``kCGWindowListOptionOnScreenOnly``; if the grab ignores the crop
bbox, the PIL crop guard crops the image and the geometry record
never lies (``PORTING.md`` Area 4).

The ``CGImage`` → PIL conversion reads the data provider bytes
directly (``CGImageGetDataProvider`` / ``CGDataProviderCopyData``)
with the raw mode derived from the image's bitmap info
(``BGRA`` is the ``CGWindowListCreateImage`` default:
32-bit little-endian, alpha first). If that path fails, the
AppKit ``NSBitmapImageRep`` TIFF round-trip is tried before
giving up. Both paths are UNVERIFIED against a real Mac
(D-MAC-6: no Mac exists): the conversion assumes CGImage data is
top-row-first (PIL raw orientation ``1``) and that a rect in
points yields ``rect × scale`` pixels — if the field check shows
a vertically flipped frame, the orientation must become ``-1``.

What is NOT here (later sub-phases): nothing — the input engine
(``_os_input``) was wired in 3d below: Quartz ``CGEvent``
type/hotkey/mouse with the Accessibility trust gate, the
takeover guard, and the ``set_value`` focus-and-type fallback.
The windows seam (``_os_windows``) was wired in 3b below:
``NSWorkspace`` + ``AXUIElement``
list/foreground/focus/minimise/maximise/close/terminate, with
the CG window number as the hwnd. ``MacBackend`` reads
``screen_size`` / ``virtual_bounds`` / ``foreground_window_rect``
from this provider only as a fallback (seams and the windows seam
answer first), so that ``last_capture_info()`` agrees with the
grabbed image.

Windows (3b) — the shape, and what is UNVERIFIED on a real Mac
(D-MAC-6: no Mac exists):

* ``hwnd`` IS the CG window number (``kCGWindowNumber``). An
  action resolves it fresh — a ``CGWindowListCopyWindowInfo``
  lookup for the owner PID + title (+ bounds as tiebreak) to the
  owning app's AX window — because a window may die between
  list and action; a dead window is an honest failure naming
  the window, never an action at stale coordinates. Titles from
  the last ``list_windows`` call are cached so a dead window can
  still be named.
* Listing needs no TCC grant; focus/minimise/maximise/close via
  AX need Accessibility trust — ``AXIsProcessTrusted`` False
  makes an action return the undeliverable sentence (with the
  exact Settings path) instead of silently doing nothing. Reads
  (list/foreground/screen_size) still work untrusted.
* macOS has no true maximise: ``maximize`` sizes the window to
  the main display's bounds, and the receipt says exactly that.
* The AX call shapes (``AXUIElementCopyAttributeValue`` returning
  ``(error, value)``, ``AXUIElementSetAttributeValue`` /
  ``AXUIElementPerformAction`` returning an ``AXError`` int,
  position/size passed as ``(x, y)`` / ``(w, h)`` tuples for
  pyobjc's AXValue conversion) are the documented pyobjc
  bindings — UNVERIFIED against a real Mac, and the code reads
  both the tuple and the bare-value shapes defensively.
* 3b decision (grab re-point, from 3a): the grab KEEPS its own
  ``CGWindowListCopyWindowInfo`` frontmost resolution
  (``_frontmost_window_info``) and is NOT re-pointed at
  ``foreground()`` — the AX path needs a readable title, so a
  failed AX read must not turn a working foreground crop into a
  full-screen grab. The backend-level ``foreground_window_rect``
  already prefers the windows seam, so the seam path still gets
  the AX-derived rect.
"""

from __future__ import annotations

import importlib
import time
import types

from core.macos_permissions import (
    accessibility_denied_hint,
    screen_recording_denied_hint,
)

__all__ = [
    "ScreenRecordingDeniedError",
    "MacNative",
    "points_to_pixels",
    "pixels_point_to_quartz",
    "pixels_rect_to_quartz",
    "quartz_rect_to_pixels",
    "display_bounds_union",
    "quartz_bounds_union_to_virtual_pixels",
    "ax_window_bounds_to_pixels",
]


class ScreenRecordingDeniedError(RuntimeError):
    """Screen Recording is denied for VYUK — raised by the grab
    instead of returning a frame. The message names the exact
    Settings path where the grant is turned on."""


# ----------------------------------------------------------------------
# Pure geometry — points (Quartz, bottom-left origin) <-> pixels
# (image / virtual desktop, top-left origin). No Mac needed.
# ----------------------------------------------------------------------

def points_to_pixels(value, scale) -> int:
    """``value`` points at backing scale ``scale`` → int pixels."""
    return int(round(float(value) * float(scale)))


def _rect_to_xywh(rect):
    """A Quartz/AppKit rect in any pyobjc shape → (x, y, w, h)
    floats, or None when it cannot be read.

    Shapes handled (pyobjc represents C structs more than one way,
    and the version on the field Mac is unverified): a flat
    4-tuple ``(x, y, w, h)``; a nested ``((x, y), (w, h))``; a
    ``CGWindowBounds`` dict with ``X``/``Y``/``Width``/``Height``
    keys (or lowercase ``x``/``y``/``width``/``height``); an object
    with ``.origin``/``.size`` or ``.x``/``.y``/``.width``/
    ``.height`` attributes."""
    if rect is None:
        return None
    try:
        if isinstance(rect, dict):
            if "X" in rect:
                return (float(rect["X"]), float(rect["Y"]),
                        float(rect["Width"]), float(rect["Height"]))
            if "x" in rect:
                return (float(rect["x"]), float(rect["y"]),
                        float(rect["width"]), float(rect["height"]))
            return None
        origin = getattr(rect, "origin", None)
        size = getattr(rect, "size", None)
        if origin is not None and size is not None:
            # origin/size may be attribute objects (.x/.y) or
            # plain (x, y) / (w, h) sequences — read both ways.
            try:
                ox, oy = float(origin.x), float(origin.y)
            except AttributeError:
                ox, oy = (float(v) for v in tuple(origin))
            try:
                w, h = float(size.width), float(size.height)
            except AttributeError:
                w, h = (float(v) for v in tuple(size))
            return (ox, oy, w, h)
        if all(hasattr(rect, attr)
               for attr in ("x", "y", "width", "height")):
            return (float(rect.x), float(rect.y),
                    float(rect.width), float(rect.height))
        seq = tuple(rect)
        if len(seq) == 4:
            return (float(seq[0]), float(seq[1]),
                    float(seq[2]), float(seq[3]))
        if len(seq) == 2:
            (ox, oy), (w, h) = seq
            return (float(ox), float(oy), float(w), float(h))
    except (TypeError, ValueError, AttributeError):
        return None
    return None


def quartz_rect_to_pixels(rect_points, main_height_points,
                          scale: float = 1.0):
    """A Quartz rect (points, bottom-left origin) → (left, top,
    right, bottom) top-left-origin pixels, right/bottom exclusive
    (the foreground-window-rect shape: ``width == right - left``).

    ``main_height_points`` is the main display's height in points —
    the anchor: the main display's top edge sits at
    ``y == main_height_points`` in Quartz coordinates, so a display
    above the main one converts to negative top pixels, and a
    display to the left converts to negative left pixels. Returns
    None when the rect cannot be read."""
    xywh = _rect_to_xywh(rect_points)
    if xywh is None:
        return None
    x, y, w, h = xywh
    s = float(scale)
    main_h = float(main_height_points)
    left = int(round(x * s))
    top = int(round((main_h - (y + h)) * s))
    right = int(round((x + w) * s))
    bottom = int(round((main_h - y) * s))
    return (left, top, right, bottom)


def pixels_point_to_quartz(x, y, main_height_points,
                           scale: float = 1.0):
    """The inverse of :func:`quartz_rect_to_pixels` for a single
    point: top-left-origin pixels ``(x, y)`` → Quartz ``(x, y)``
    points, bottom-left origin (``element_at`` hands the point to
    ``AXUIElementCopyElementAtPosition``). Returns None when the
    point cannot be read or the scale is 0."""
    try:
        px, py = float(x), float(y)
        s = float(scale)
        if s <= 0:
            return None
    except (TypeError, ValueError):
        return None
    return (px / s, float(main_height_points) - py / s)


def pixels_rect_to_quartz(rect_pixels, main_height_points,
                          scale: float = 1.0):
    """The inverse of :func:`quartz_rect_to_pixels`: a top-left
    pixel rect ``(left, top, right, bottom)`` → Quartz
    ``(x, y, w, h)`` points, bottom-left origin. Used when the
    caller passes an explicit pixel crop (the seam path) and it
    must be handed to ``CGWindowListCreateImage`` in points.
    Returns None when the rect cannot be read or the scale is 0."""
    try:
        left, top, right, bottom = (int(v) for v in rect_pixels)
        s = float(scale)
        if s <= 0:
            return None
    except (TypeError, ValueError):
        return None
    main_h = float(main_height_points)
    x = left / s
    w = (right - left) / s
    h = (bottom - top) / s
    y = main_h - bottom / s
    return (x, y, w, h)


def ax_window_bounds_to_pixels(bounds, main_height_points,
                               scale: float = 1.0):
    """A foreground-window bounds value — a ``CGWindowBounds`` dict
    from ``CGWindowListCopyWindowInfo`` or an ``(x, y, w, h)``
    points rect — → the (left, top, right, bottom) top-left-pixel
    rect, or None when it cannot be read. This is the
    ``foreground_window_rect`` conversion."""
    return quartz_rect_to_pixels(bounds, main_height_points, scale)


def display_bounds_union(bounds_points):
    """The union of display bounds rects (each ``(x, y, w, h)`` in
    Quartz points, bottom-left origin) → ``(min_x, min_y, max_x,
    max_y)`` in points, or None for an empty list."""
    rects = []
    for bounds in bounds_points or ():
        xywh = _rect_to_xywh(bounds)
        if xywh is not None:
            rects.append(xywh)
    if not rects:
        return None
    min_x = min(r[0] for r in rects)
    min_y = min(r[1] for r in rects)
    max_x = max(r[0] + r[2] for r in rects)
    max_y = max(r[1] + r[3] for r in rects)
    return (min_x, min_y, max_x, max_y)


def quartz_bounds_union_to_virtual_pixels(bounds_points,
                                          main_height_points,
                                          scale: float = 1.0):
    """The union of display bounds rects → ``(left, top, right,
    bottom)`` INCLUSIVE top-left-origin pixels of the virtual
    desktop (the ``virtual_bounds`` shape: ``right == width - 1``
    for a single display at the origin), anchored at the main
    display's top-left. Returns None for an empty list."""
    union = display_bounds_union(bounds_points)
    if union is None:
        return None
    min_x, min_y, max_x, max_y = union
    s = float(scale)
    main_h = float(main_height_points)
    left = int(round(min_x * s))
    top = int(round((main_h - max_y) * s))
    right = int(round(max_x * s)) - 1
    bottom = int(round((main_h - min_y) * s)) - 1
    return (left, top, right, bottom)


# ----------------------------------------------------------------------
# CGImage -> PIL
# ----------------------------------------------------------------------

# kCGBitmapByteOrderMask (0x7000) / kCGImageAlphaInfoMask (0x1F)
# values, from CoreGraphics CGImage.h — the byte layout of the
# data-provider bytes depends on both halves of bitmapInfo.
_BYTE_ORDER_MASK = 0x7000
_BYTE_ORDER_32_LITTLE = 0x2000
_BYTE_ORDER_32_BIG = 0x4000
_ALPHA_INFO_MASK = 0x1F
_ALPHA_FIRST = (2, 3, 6)  # PremultipliedFirst, First, NoneSkipFirst
_ALPHA_LAST = (1, 4, 5)  # PremultipliedLast, Last, NoneSkipLast


def _rawmode_for_bitmap_info(bitmap_info: int) -> str:
    """The PIL raw decoder mode for a 32-bit CGImage's bytes, from
    its ``CGImageGetBitmapInfo`` value. ``CGWindowListCreateImage``
    returns 32-bit little-endian alpha-first (``BGRA``) on modern
    macOS; anything else is read off the two halves of the value.
    Unknown layouts default to ``BGRA`` — the documented default —
    rather than guessing a different order."""
    try:
        info = int(bitmap_info)
    except (TypeError, ValueError):
        return "BGRA"
    byte_order = info & _BYTE_ORDER_MASK
    alpha = info & _ALPHA_INFO_MASK
    little = byte_order == _BYTE_ORDER_32_LITTLE
    big = byte_order in (_BYTE_ORDER_32_BIG, 0)
    if little and alpha in _ALPHA_FIRST:
        return "BGRA"
    if little and alpha in _ALPHA_LAST:
        return "ABGR"
    if big and alpha in _ALPHA_FIRST:
        return "ARGB"
    if big and alpha in _ALPHA_LAST:
        return "RGBA"
    return "BGRA"


def _cgimage_to_pil(cgimage, quartz):
    """A ``CGImage`` → PIL ``RGBA`` image via the data-provider
    bytes. Raises ``RuntimeError`` when the image cannot be read
    (empty, an unsupported bit depth, or truncated bytes) — the
    caller phrases it, and no partial frame is returned.

    Assumes the provider bytes are top-row-first (PIL raw
    orientation ``1``) and honour ``CGImageGetBytesPerRow`` as the
    row stride. Both are UNVERIFIED on a real Mac (D-MAC-6): if
    the field check shows a vertically flipped frame, the
    orientation must become ``-1``."""
    from PIL import Image

    width = int(quartz.CGImageGetWidth(cgimage))
    height = int(quartz.CGImageGetHeight(cgimage))
    if width <= 0 or height <= 0:
        raise RuntimeError(
            "Screen capture produced an empty image, so no "
            "screenshot was taken.")
    bits = int(quartz.CGImageGetBitsPerPixel(cgimage))
    bytes_per_row = int(quartz.CGImageGetBytesPerRow(cgimage))
    if bytes_per_row <= 0:
        raise RuntimeError(
            "Screen capture produced an image whose row layout "
            "could not be read, so no screenshot was taken.")
    try:
        provider = quartz.CGImageGetDataProvider(cgimage)
        raw = bytes(quartz.CGDataProviderCopyData(provider))
    except Exception as exc:  # noqa: BLE001 — unreadable pixels refuse
        raise RuntimeError(
            "Screen capture produced an image whose pixel data "
            "could not be read, so no screenshot was taken."
            ) from exc
    needed = bytes_per_row * height
    if len(raw) < needed:
        raise RuntimeError(
            "Screen capture produced an image with truncated "
            "pixel data, so no screenshot was taken.")
    if bits == 32:
        try:
            bitmap_info = int(quartz.CGImageGetBitmapInfo(cgimage))
        except Exception:  # noqa: BLE001 — unreadable info → default
            bitmap_info = 0x2002
        rawmode = _rawmode_for_bitmap_info(bitmap_info)
        return Image.frombytes("RGBA", (width, height),
                               raw[:needed], "raw", rawmode,
                               bytes_per_row, 1)
    if bits == 24:
        try:
            bitmap_info = int(quartz.CGImageGetBitmapInfo(cgimage))
        except Exception:  # noqa: BLE001 — unreadable info → default
            bitmap_info = 0x2000
        byte_order = bitmap_info & _BYTE_ORDER_MASK
        rawmode = "BGR" if byte_order == _BYTE_ORDER_32_LITTLE else "RGB"
        return Image.frombytes("RGB", (width, height),
                               raw[:needed], "raw", rawmode,
                               bytes_per_row, 1)
    raise RuntimeError(
        f"Screen capture produced an image with {bits} bits per "
        "pixel, which VYUK cannot read, so no screenshot was taken.")


def _cgimage_to_pil_via_appkit(cgimage, appkit):
    """Fallback conversion through ``NSBitmapImageRep``'s TIFF
    representation. Only used when the data-provider path fails;
    the TIFF round-trip handles colour space and byte order
    itself, at the cost of an extra encode/decode. Raises
    ``RuntimeError`` (never a raw AppKit error) when it fails."""
    import io

    from PIL import Image

    try:
        rep = appkit.NSBitmapImageRep.alloc().initWithCGImage_(cgimage)
        tiff = bytes(rep.TIFFRepresentation())
    except Exception as exc:  # noqa: BLE001 — unreadable pixels refuse
        raise RuntimeError(
            "Screen capture produced an image VYUK could not "
            "read, so no screenshot was taken.") from exc
    try:
        with Image.open(io.BytesIO(tiff)) as image:
            return image.copy()
    except Exception as exc:  # noqa: BLE001 — unreadable pixels refuse
        raise RuntimeError(
            "Screen capture produced an image VYUK could not "
            "read, so no screenshot was taken.") from exc


# ----------------------------------------------------------------------
# The native seam provider
# ----------------------------------------------------------------------

def _window_info_value(entry, keys):
    """One value out of a ``CGWindowListCopyWindowInfo`` entry,
    trying each key spelling in turn. pyobjc hands the entry over
    as a dict keyed by the ``kCGWindow*`` constant names; fakes
    (and a defensive reader) use the short names. Objects with
    attributes are read the same way. Returns None when no key
    is present."""
    if entry is None:
        return None
    if isinstance(entry, dict):
        for key in keys:
            if key in entry:
                return entry[key]
        return None
    for key in keys:
        value = getattr(entry, key, None)
        if value is not None:
            return value
    return None


class MacNative:
    """The macOS native seam provider (screenshot 3a, windows 3b,
    accessibility 3c, input 3d).

    ``frameworks`` is an injectable namespace/object with
    ``Quartz`` / ``AppKit`` / ``ApplicationServices`` attributes
    (tests inject fakes); ``None`` (the default) means "load the
    real pyobjc modules lazily on first use". ``ApplicationServices``
    is best-effort for the screenshot area (which never needs it)
    and required by 3b/3c/3d (the Accessibility trust gate).
    """

    def __init__(self, frameworks=None) -> None:
        self._frameworks = frameworks
        self._frameworks_cache = None  # (frameworks | None, reason)
        self._last_grab_info = None
        self._window_titles = {}  # CG window number -> title, last list
        self._a11y_live = {}  # id(element dict) -> live AX record (3c)
        # M3 (Mac catch-up): keys currently held down by
        # input_hold_key, name -> {"kind", "code", "flags"}.
        # The watchdog that caps a cross-call hold lives in the
        # caller (core/desktop/control_input.py), which releases
        # through input_release_key; this dict is only the record
        # of what is down, so a release posts the matching key-up.
        self._held_keys: dict = {}

    # -- framework loading ------------------------------------------

    def _load_frameworks(self):
        """(frameworks, reason). The result is cached per instance.
        An injected namespace is used as-is when it carries a
        ``Quartz`` attribute; a missing pyobjc reports unavailable
        with a reason and never raises."""
        if self._frameworks is not None:
            if getattr(self._frameworks, "Quartz", None) is not None:
                return self._frameworks, ""
            return None, ("the injected native frameworks carry no "
                          "Quartz module, so no macOS capture can run")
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
            appkit = importlib.import_module("AppKit")
        except Exception:  # noqa: BLE001 — AppKit is a fallback only
            appkit = None
        try:
            app_services = importlib.import_module(
                "ApplicationServices")
        except Exception:  # noqa: BLE001 — 3b/3c need it, 3a does not
            app_services = None
        result = (types.SimpleNamespace(
            Quartz=quartz, AppKit=appkit,
            ApplicationServices=app_services), "")
        self._frameworks_cache = result
        return result

    def frameworks_available(self):
        """(True, '') when the native frameworks can load, else
        (False, reason). Never raises."""
        try:
            frameworks, reason = self._load_frameworks()
        except Exception as exc:  # noqa: BLE001 — a failing loader is unavailable
            return False, (f"native frameworks could not be loaded "
                           f"({type(exc).__name__}: {exc})")
        return frameworks is not None, reason

    def _quartz(self):
        """The Quartz module, or None when the frameworks are
        unavailable."""
        frameworks, _reason = self._load_frameworks()
        if frameworks is None:
            return None
        return getattr(frameworks, "Quartz", None)

    def _quartz_const(self, name, default):
        """A Quartz constant by pyobjc name, or ``default``
        (the documented literal) when the binding omits it."""
        quartz = self._quartz()
        if quartz is None:
            return default
        value = getattr(quartz, name, None)
        return default if value is None else value

    # -- denial ------------------------------------------------------

    def _check_screen_recording(self, quartz):
        """Raise before any frame is taken when the Screen Recording
        grant is denied (or cannot be probed). The no-prompt
        preflight ``CGPreflightScreenCaptureAccess`` is the check —
        the prompting ``CGRequestScreenCaptureAccess`` variant is
        never called, and a missing/failing probe refuses rather
        than proceeding blind (a denied grant yields a
        wallpaper-only frame)."""
        preflight = getattr(quartz, "CGPreflightScreenCaptureAccess",
                            None)
        if preflight is None:
            raise RuntimeError(
                "Screen Recording denial detection is unavailable "
                "on this system — CGPreflightScreenCaptureAccess "
                "is missing from Quartz — so no capture was taken "
                "rather than risk a desktop-background frame.")
        try:
            granted = bool(preflight())
        except Exception as exc:  # noqa: BLE001 — a failing probe refuses
            raise RuntimeError(
                "Screen Recording denial detection failed "
                f"({type(exc).__name__}: {exc}), so no capture "
                "was taken rather than risk a desktop-background "
                "frame.") from exc
        if not granted:
            hint = screen_recording_denied_hint("darwin")
            raise ScreenRecordingDeniedError(
                hint or "Screen Recording is off for VYUK, so the "
                       "screen cannot be read.")

    # -- displays ----------------------------------------------------

    def _main_bounds_points(self):
        """The main display's bounds ``(x, y, w, h)`` in Quartz
        points (bottom-left origin), or None. Quartz first
        (``CGDisplayBounds(CGMainDisplayID())``); AppKit's main
        screen as the fallback."""
        quartz = self._quartz()
        if quartz is None:
            return None
        try:
            main_id = quartz.CGMainDisplayID()
            rect = _rect_to_xywh(quartz.CGDisplayBounds(main_id))
            if rect is not None:
                return rect
        except Exception:  # noqa: BLE001 — fall through to AppKit
            pass
        frameworks, _reason = self._load_frameworks()
        appkit = getattr(frameworks, "AppKit", None) \
            if frameworks is not None else None
        if appkit is None:
            return None
        try:
            return _rect_to_xywh(appkit.NSScreen.mainScreen().frame())
        except Exception:  # noqa: BLE001 — unknown bounds
            return None

    def _display_bounds_points(self):
        """Every display's bounds ``[(x, y, w, h), ...]`` in Quartz
        points. ``NSScreen.screens()`` when AppKit is present (the
        multi-display union); the main display only otherwise."""
        frameworks, _reason = self._load_frameworks()
        if frameworks is None:
            return None
        appkit = getattr(frameworks, "AppKit", None)
        if appkit is not None:
            try:
                bounds = []
                for screen in appkit.NSScreen.screens():
                    rect = _rect_to_xywh(screen.frame())
                    if rect is not None:
                        bounds.append(rect)
                if bounds:
                    return bounds
            except Exception:  # noqa: BLE001 — main-display fallback
                pass
        main = self._main_bounds_points()
        return [main] if main is not None else None

    def _main_scale(self):
        """The main display's backing scale factor (pixels per
        point: 1.0 non-Retina, 2.0 Retina), or None when it cannot
        be read. ``NSScreen.mainScreen().backingScaleFactor()``
        first; the Quartz pixel/point width ratio as the fallback.
        Mixed-scale multi-display setups use this one scale for
        every conversion (a known approximation — see the module
        docstring)."""
        frameworks, _reason = self._load_frameworks()
        if frameworks is None:
            return None
        quartz = getattr(frameworks, "Quartz", None)
        appkit = getattr(frameworks, "AppKit", None)
        if appkit is not None:
            try:
                scale = float(
                    appkit.NSScreen.mainScreen().backingScaleFactor())
                if scale > 0:
                    return scale
            except Exception:  # noqa: BLE001 — Quartz fallback
                pass
        if quartz is None:
            return None
        try:
            main_id = quartz.CGMainDisplayID()
            bounds = _rect_to_xywh(quartz.CGDisplayBounds(main_id))
            pixels_wide = float(quartz.CGDisplayPixelsWide(main_id))
            if bounds is not None and bounds[2] > 0 and pixels_wide > 0:
                return pixels_wide / bounds[2]
        except Exception:  # noqa: BLE001 — unknown scale
            pass
        return None

    def screen_size(self):
        """(width, height) true pixels of the main display, or
        None when the frameworks are unavailable or the size
        cannot be read. Never raises."""
        quartz = self._quartz()
        if quartz is None:
            return None
        try:
            main_id = quartz.CGMainDisplayID()
            return (int(quartz.CGDisplayPixelsWide(main_id)),
                    int(quartz.CGDisplayPixelsHigh(main_id)))
        except Exception:  # noqa: BLE001 — AppKit fallback
            pass
        frameworks, _reason = self._load_frameworks()
        appkit = getattr(frameworks, "AppKit", None) \
            if frameworks is not None else None
        if appkit is None:
            return None
        try:
            main = appkit.NSScreen.mainScreen()
            rect = _rect_to_xywh(main.frame())
            scale = float(main.backingScaleFactor())
            if rect is None or scale <= 0:
                return None
            return (points_to_pixels(rect[2], scale),
                    points_to_pixels(rect[3], scale))
        except Exception:  # noqa: BLE001 — unknown size
            return None

    def list_displays(self):
        """``[{index, left, top, width, height, scale_x, scale_y,
        primary}]`` — every display in true pixels, top-left
        origin, or [] when the displays cannot be read. Never
        raises.

        Mac Phase 4a: the monitor-table source for the click
        ladder (``monitors.read_table``) and the capture owner's
        ``outputs()`` on darwin. Built from the NSScreen bounds
        (Quartz points, bottom-left origin) converted with the
        same flip-Y + main-scale math as the foreground rect;
        the display whose bounds match the main display is
        primary (index 0 when none matches). Mixed-scale
        multi-display setups use the MAIN display's scale for
        every display (the Phase 3 known approximation —
        per-display ``backingScaleFactor`` is not read here)."""
        try:
            bounds = self._display_bounds_points()
            main = self._main_bounds_points()
            if not bounds or main is None:
                return []
            scale = self._main_scale() or 1.0
            main_h = float(main[3])
            main_xywh = tuple(int(v) for v in main)
            displays = []
            for i, rect in enumerate(bounds):
                pixels = ax_window_bounds_to_pixels(rect, main_h, scale)
                if pixels is None:
                    continue
                left, top, right, bottom = pixels
                displays.append({
                    "index": i,
                    "left": int(left), "top": int(top),
                    "width": int(right - left),
                    "height": int(bottom - top),
                    "scale_x": float(scale), "scale_y": float(scale),
                    "primary": (tuple(int(v) for v in rect)
                                == main_xywh),
                })
            if displays and not any(d["primary"] for d in displays):
                displays[0]["primary"] = True
            return displays
        except Exception:  # noqa: BLE001 — unknown displays
            return []

    def virtual_bounds(self):
        """(left, top, right, bottom) INCLUSIVE top-left-origin
        pixels of the virtual desktop (all displays), or None.
        Never raises."""
        try:
            bounds = self._display_bounds_points()
            main = self._main_bounds_points()
            if not bounds or main is None:
                return None
            scale = self._main_scale() or 1.0
            return quartz_bounds_union_to_virtual_pixels(
                bounds, main[3], scale)
        except Exception:  # noqa: BLE001 — unknown bounds
            return None

    # -- foreground window -------------------------------------------

    def _frontmost_window_info(self, quartz):
        """(bounds_xywh_points, window_id) for the frontmost normal
        on-screen window, or None. ``CGWindowListCopyWindowInfo``
        returns windows front-to-back; the first layer-0 on-screen
        entry with readable bounds wins (menu bar, Dock and other
        system layers are skipped). The bounds are Quartz points,
        bottom-left origin."""
        try:
            window_list = quartz.CGWindowListCopyWindowInfo(
                quartz.kCGWindowListOptionOnScreenOnly,
                quartz.kCGNullWindowID)
        except Exception:  # noqa: BLE001 — no foreground rect
            return None
        if not window_list:
            return None
        for entry in window_list:
            try:
                layer = _window_info_value(
                    entry, ("kCGWindowLayer", "Layer"))
                if layer is not None and int(layer) != 0:
                    continue
                onscreen = _window_info_value(
                    entry, ("kCGWindowIsOnscreen", "IsOnscreen"))
                if onscreen is False:
                    continue
                rect = _rect_to_xywh(_window_info_value(
                    entry, ("kCGWindowBounds", "Bounds")))
                if rect is None:
                    continue
                wid = _window_info_value(
                    entry, ("kCGWindowNumber", "Number"))
                return rect, (int(wid) if wid is not None else None)
            except (TypeError, ValueError):
                continue
        return None

    def foreground_window_rect_pixels(self):
        """(left, top, right, bottom) top-left pixels of the
        frontmost on-screen window (the ``foreground_window_rect``
        shape), or None when no foreground window can be
        determined. Never raises. 3b's windows seam supersedes
        this — the backend asks the seam first. The grab itself
        keeps this CG-list resolution (see the module docstring:
        re-pointing it at ``foreground()`` would let a failed AX
        title read turn a working crop into a full-screen grab)."""
        try:
            quartz = self._quartz()
            if quartz is None:
                return None
            info = self._frontmost_window_info(quartz)
            if info is None:
                return None
            bounds_points, _wid = info
            main = self._main_bounds_points()
            if main is None:
                return None
            scale = self._main_scale() or 1.0
            return ax_window_bounds_to_pixels(
                bounds_points, main[3], scale)
        except Exception:  # noqa: BLE001 — unknown rect
            return None

    # -- windows (Phase 3b) ------------------------------------------
    #
    # NSWorkspace + AXUIElement. The CG window number is the hwnd;
    # every action re-resolves it through the live window list, so
    # a window that died between list and action is an honest
    # failure naming the window, never an action at stale
    # coordinates. Listing/foreground are reads (no TCC grant
    # needed); the acting methods need Accessibility trust and
    # refuse with the Settings path when AXIsProcessTrusted is
    # False. All methods here never raise — failures are honest
    # return values (None / [] / a failure sentence / 0).

    # AX attribute/action names (the real CFString values) used
    # when the framework does not carry the constant — pyobjc's
    # ApplicationServices normally provides them.
    _AX_DEFAULTS = {
        "kAXFocusedWindowAttribute": "AXFocusedWindow",
        "kAXWindowsAttribute": "AXWindows",
        "kAXTitleAttribute": "AXTitle",
        "kAXPositionAttribute": "AXPosition",
        "kAXSizeAttribute": "AXSize",
        "kAXMinimizedAttribute": "AXMinimized",
        "kAXCloseButtonAttribute": "AXCloseButton",
        "kAXRaiseAction": "AXRaise",
        "kAXPressAction": "AXPress",
        # 3c — accessibility tree/find/click/type.
        "kAXChildrenAttribute": "AXChildren",
        "kAXDescriptionAttribute": "AXDescription",
        "kAXRoleAttribute": "AXRole",
        "kAXEnabledAttribute": "AXEnabled",
        "kAXHiddenAttribute": "AXHidden",
        "kAXValueAttribute": "AXValue",
        "kAXFocusedAttribute": "AXFocused",
        "kAXFocusedUIElementAttribute": "AXFocusedUIElement",
    }

    # 3c — AX role → the Windows-style control-type name the UI
    # uses. Unmapped roles pass through as their raw AX role
    # string (never ""); a role that cannot be read at all is the
    # only case that yields "" (and is_password None — UNKNOWN).
    _AX_ROLE_MAP = {
        "AXButton": "Button",
        "AXCheckBox": "CheckBox",
        "AXRadioButton": "RadioButton",
        "AXTextField": "Edit",
        "AXSecureTextField": "Edit",
        "AXTextArea": "Edit",
        "AXStaticText": "Text",
        "AXMenuItem": "MenuItem",
        "AXMenu": "Menu",
        "AXMenuBar": "MenuBar",
        "AXWindow": "Window",
        "AXScrollArea": "Pane",
        "AXSplitter": "Pane",
        "AXPopUpButton": "ComboBox",
        "AXComboBox": "ComboBox",
        "AXGroup": "Group",
        "AXToolbar": "ToolBar",
        "AXSlider": "Slider",
        "AXProgressIndicator": "ProgressBar",
        "AXImage": "Image",
        "AXLink": "Hyperlink",
        "AXTable": "Table",
        "AXRow": "Row",
        "AXCell": "Cell",
        "AXList": "List",
        "AXOutline": "Tree",
        "AXTabGroup": "Tab",
        "AXDisclosureTriangle": "Button",
    }

    # NSApplicationActivateIgnoringOtherApps (NSRunningApplication.h).
    _NS_ACTIVATE_IGNORING_OTHER_APPS = 1 << 0

    def _ax_const(self, name):
        """An AX constant's value: ApplicationServices first,
        then AppKit/Quartz, then the literal CFString name."""
        frameworks, _reason = self._load_frameworks()
        if frameworks is not None:
            for module in (getattr(frameworks, "ApplicationServices",
                                   None),
                           getattr(frameworks, "AppKit", None),
                           getattr(frameworks, "Quartz", None)):
                if module is not None:
                    value = getattr(module, name, None)
                    if value is not None:
                        return value
        return self._AX_DEFAULTS[name]

    def _ax_services(self):
        """The ApplicationServices module (AXUIElement lives
        there), or None when the frameworks are unavailable."""
        frameworks, _reason = self._load_frameworks()
        if frameworks is None:
            return None
        return getattr(frameworks, "ApplicationServices", None)

    def _ax_trusted(self):
        """True when AXIsProcessTrusted reports the Accessibility
        grant, False when it reports untrusted, None when the
        probe is unavailable (unknown — the action's own result
        is then the verdict, never a guessed denial)."""
        services = self._ax_services()
        if services is None:
            return None
        probe = getattr(services, "AXIsProcessTrusted", None)
        if probe is None:
            return None
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 — an unreadable probe is unknown
            return None

    def _ax_undeliverable(self):
        """The undeliverable sentence when untrusted, else None.
        Actions call this first; reads never do."""
        if self._ax_trusted() is False:
            hint = accessibility_denied_hint("darwin")
            return hint or ("macOS has Accessibility off for VYUK, "
                            "so window control cannot be delivered.")
        return None

    def _ax_copy(self, element, attr):
        """``AXUIElementCopyAttributeValue`` → ``(err, value)``.
        ``err`` is 0 on success, nonzero on failure, None when
        the AX API is unavailable. pyobjc returns ``(error,
        value)``; a bare value is read as success (defensive —
        the binding shape on the field Mac is unverified)."""
        services = self._ax_services()
        if services is None or element is None:
            return None, None
        fn = getattr(services, "AXUIElementCopyAttributeValue", None)
        if fn is None:
            return None, None
        try:
            result = fn(element, attr)
        except Exception:  # noqa: BLE001 — an unreadable attribute refuses
            return -1, None
        if isinstance(result, tuple) and len(result) == 2 \
                and isinstance(result[0], int):
            return result[0], result[1]
        return 0, result

    def _ax_set(self, element, attr, value):
        """``AXUIElementSetAttributeValue`` → the AXError int
        (0 = success), or None when the AX API is unavailable."""
        services = self._ax_services()
        if services is None or element is None:
            return None
        fn = getattr(services, "AXUIElementSetAttributeValue", None)
        if fn is None:
            return None
        try:
            result = fn(element, attr, value)
        except Exception:  # noqa: BLE001 — an unsettable attribute refuses
            return -1
        if isinstance(result, tuple) and len(result) >= 1 \
                and isinstance(result[0], int):
            return result[0]
        if isinstance(result, int):
            return result
        return 0

    def _ax_perform(self, element, action):
        """``AXUIElementPerformAction`` → the AXError int
        (0 = success), or None when the AX API is unavailable."""
        services = self._ax_services()
        if services is None or element is None:
            return None
        fn = getattr(services, "AXUIElementPerformAction", None)
        if fn is None:
            return None
        try:
            result = fn(element, action)
        except Exception:  # noqa: BLE001 — an unperformable action refuses
            return -1
        if isinstance(result, tuple) and len(result) >= 1 \
                and isinstance(result[0], int):
            return result[0]
        if isinstance(result, int):
            return result
        return 0

    @staticmethod
    def _ax_point(value):
        """An AX position/size value → ``(x, y)`` floats, or None.
        Handles a ``(x, y)`` tuple, an object with ``.x``/``.y``,
        and a dict — pyobjc's AXValue shape is unverified."""
        if value is None:
            return None
        try:
            if isinstance(value, dict):
                return (float(value["x"]), float(value["y"]))
            if hasattr(value, "x") and hasattr(value, "y"):
                return (float(value.x), float(value.y))
            x, y = tuple(value)
            return (float(x), float(y))
        except (TypeError, ValueError, KeyError, AttributeError):
            return None

    def _ax_element_for_pid(self, pid):
        """The AXUIElement for an app's PID, or None."""
        services = self._ax_services()
        if services is None:
            return None
        fn = getattr(services, "AXUIElementCreateApplication", None)
        if fn is None:
            return None
        try:
            element = fn(int(pid))
        except Exception:  # noqa: BLE001 — no AX element for this PID
            return None
        return element

    def _workspace(self):
        """The shared NSWorkspace, or None."""
        frameworks, _reason = self._load_frameworks()
        if frameworks is None:
            return None
        appkit = getattr(frameworks, "AppKit", None)
        if appkit is None:
            return None
        workspace_cls = getattr(appkit, "NSWorkspace", None)
        if workspace_cls is None:
            return None
        try:
            return workspace_cls.sharedWorkspace()
        except Exception:  # noqa: BLE001 — no workspace
            return None

    @staticmethod
    def _call_or_value(obj, name):
        """``obj.name()`` when it is a method, else the attribute
        value — pyobjc NSRunningApplication methods, read either
        way so fakes may use plain attributes."""
        attr = getattr(obj, name, None)
        if callable(attr):
            try:
                return attr()
            except Exception:  # noqa: BLE001 — unreadable
                return None
        return attr

    def _running_apps(self):
        """``NSWorkspace.runningApplications`` → a list, or []."""
        workspace = self._workspace()
        if workspace is None:
            return []
        try:
            apps = self._call_or_value(workspace, "runningApplications")
        except Exception:  # noqa: BLE001 — no app list
            return []
        return list(apps or [])

    def _frontmost_app(self):
        """The frontmost NSRunningApplication: ``frontmostApplication()``
        first, then the active entry of ``runningApplications``."""
        workspace = self._workspace()
        if workspace is None:
            return None
        try:
            app = self._call_or_value(workspace, "frontmostApplication")
        except Exception:  # noqa: BLE001 — fall through to the list
            app = None
        if app is not None:
            return app
        for candidate in self._running_apps():
            if self._call_or_value(candidate, "isActive"):
                return candidate
        return None

    def _window_list_entries(self):
        """The live ``CGWindowListCopyWindowInfo`` entries (front-
        to-back), or [] when the list cannot be read."""
        quartz = self._quartz()
        if quartz is None:
            return []
        try:
            entries = quartz.CGWindowListCopyWindowInfo(
                quartz.kCGWindowListOptionOnScreenOnly,
                quartz.kCGNullWindowID)
        except Exception:  # noqa: BLE001 — no window list
            return []
        return list(entries or [])

    @staticmethod
    def _entry_number(entry):
        value = _window_info_value(entry, ("kCGWindowNumber", "Number"))
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _entry_title(entry):
        value = _window_info_value(entry, ("kCGWindowName", "Name"))
        if value is None:
            return None
        title = str(value)
        return title if title.strip() else None

    @staticmethod
    def _entry_pid(entry):
        value = _window_info_value(
            entry, ("kCGWindowOwnerPID", "OwnerPID"))
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _entry_owner_name(entry):
        value = _window_info_value(
            entry, ("kCGWindowOwnerName", "OwnerName"))
        if value is None:
            return None
        name = str(value)
        return name if name.strip() else None

    @staticmethod
    def _entry_layer(entry):
        value = _window_info_value(entry, ("kCGWindowLayer", "Layer"))
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    def list_windows(self):
        """``[(window_number, title)]`` for titled on-screen
        layer-0 windows, frontmost first. Desktop elements carry
        no title (and system layers are skipped), so the titled
        filter is what excludes them. Never raises; [] when the
        list cannot be read. Titles are cached so a window that
        dies between list and action can still be named."""
        entries = self._window_list_entries()
        windows = []
        titles = {}
        for entry in entries:
            layer = self._entry_layer(entry)
            if layer is not None and layer != 0:
                continue
            onscreen = _window_info_value(
                entry, ("kCGWindowIsOnscreen", "IsOnscreen"))
            if onscreen is False:
                continue
            number = self._entry_number(entry)
            if number is None:
                continue
            title = self._entry_title(entry)
            if title is None:
                continue
            windows.append((number, title))
            titles[number] = title
        self._window_titles = titles
        return windows

    def list_windows_rects(self):
        """``[(window_number, title, left, top, right, bottom)]``
        for titled on-screen layer-0 windows, frontmost first —
        rects in true pixels, top-left origin. Mac Phase 4b: the
        bring-to-front source for the click ladder (the plain
        ``list_windows`` pairs carry no rect, so the ladder could
        not tell which window covers a point). Same filtering as
        ``list_windows``; a window whose bounds cannot be read is
        skipped rather than listed with a guessed rect. Never
        raises; [] when the list cannot be read."""
        try:
            entries = self._window_list_entries()
            main = self._main_bounds_points()
            if main is None:
                return []
            scale = self._main_scale() or 1.0
            windows = []
            for entry in entries:
                layer = self._entry_layer(entry)
                if layer is not None and layer != 0:
                    continue
                onscreen = _window_info_value(
                    entry, ("kCGWindowIsOnscreen", "IsOnscreen"))
                if onscreen is False:
                    continue
                number = self._entry_number(entry)
                if number is None:
                    continue
                title = self._entry_title(entry)
                if title is None:
                    continue
                rect = ax_window_bounds_to_pixels(
                    _window_info_value(
                        entry, ("kCGWindowBounds", "Bounds")),
                    main[3], scale)
                if rect is None:
                    continue
                left, top, right, bottom = (int(v) for v in rect)
                if right <= left or bottom <= top:
                    continue
                windows.append((number, title, left, top,
                                right, bottom))
            return windows
        except Exception:  # noqa: BLE001 — unknown list
            return []

    def _cg_entry_for_pid_title(self, pid, title, bounds_points=None):
        """The live window-list entry for an app PID + title, or
        None. With several same-title windows the AX bounds
        (points) break the tie; without bounds the first match
        wins."""
        candidates = []
        for entry in self._window_list_entries():
            if self._entry_pid(entry) != pid:
                continue
            if self._entry_title(entry) != title:
                continue
            candidates.append(entry)
        if not candidates:
            return None
        if len(candidates) == 1 or bounds_points is None:
            return candidates[0]
        for entry in candidates:
            bounds = _rect_to_xywh(_window_info_value(
                entry, ("kCGWindowBounds", "Bounds")))
            if bounds is None:
                continue
            if all(abs(a - b) <= 1.0
                   for a, b in zip(bounds, bounds_points)):
                return entry
        return candidates[0]

    def _ax_focused_window(self, app_element):
        """The app element's focused AX window: ``kAXFocusedWindowAttribute``
        first, then the first entry of ``kAXWindowsAttribute``."""
        err, focused = self._ax_copy(
            app_element, self._ax_const("kAXFocusedWindowAttribute"))
        if err == 0 and focused is not None:
            return focused
        err, windows = self._ax_copy(
            app_element, self._ax_const("kAXWindowsAttribute"))
        if err == 0 and windows:
            try:
                return list(windows)[0]
            except TypeError:
                return None
        return None

    def foreground(self):
        """``{"hwnd", "title", "rect", "process"}`` for the
        frontmost app's focused AX window, or None. The title
        comes from the AX focused window (there is no global
        foreground-title API); the rect is the AX position/size
        converted points→pixels with the 3a geometry helpers; the
        process name is the CG window-list owner name for that
        PID (never invented — None when the lookup finds no
        entry). An unreadable title → None (unknown, never "").
        Never raises."""
        try:
            frameworks, _reason = self._load_frameworks()
            if frameworks is None:
                return None
            quartz = getattr(frameworks, "Quartz", None)
            if quartz is None:
                return None
            app = self._frontmost_app()
            if app is None:
                return None
            pid = self._call_or_value(app, "processIdentifier")
            if pid is None:
                return None
            pid = int(pid)
            app_element = self._ax_element_for_pid(pid)
            if app_element is None:
                return None
            focused = self._ax_focused_window(app_element)
            if focused is None:
                return None
            err, title = self._ax_copy(
                focused, self._ax_const("kAXTitleAttribute"))
            if err != 0 or title is None \
                    or not str(title).strip():
                return None
            title = str(title)
            rect = None
            bounds_points = None
            main = self._main_bounds_points()
            if main is not None:
                scale = self._main_scale() or 1.0
                err_p, pos = self._ax_copy(
                    focused, self._ax_const("kAXPositionAttribute"))
                err_s, size = self._ax_copy(
                    focused, self._ax_const("kAXSizeAttribute"))
                point = self._ax_point(pos) if err_p == 0 else None
                extent = self._ax_point(size) if err_s == 0 else None
                if point is not None and extent is not None:
                    bounds_points = (point[0], point[1],
                                     extent[0], extent[1])
                    rect = quartz_rect_to_pixels(
                        bounds_points, main[3], scale)
            hwnd = None
            process = None
            entry = self._cg_entry_for_pid_title(
                pid, title, bounds_points)
            if entry is not None:
                hwnd = self._entry_number(entry)
                process = self._entry_owner_name(entry)
            return {"hwnd": hwnd, "title": title, "rect": rect,
                    "process": process}
        except Exception:  # noqa: BLE001 — unknown foreground
            return None

    def _resolve_ax_window(self, hwnd):
        """``(ax_element, entry, title)`` for a CG window number:
        the live list entry (owner PID + title + bounds) resolved
        to the owning app's AX window with the matching title
        (bounds as tiebreak). ``(None, None, title)`` when the
        window is gone from the live list (``title`` from the
        last ``list_windows`` cache when known, else None);
        ``(None, entry, title)`` when the window is listed but
        no AX window matches it. Never raises."""
        try:
            hwnd = int(hwnd)
        except (TypeError, ValueError):
            return None, None, None
        title = self._window_titles.get(hwnd)
        entry = None
        for candidate in self._window_list_entries():
            if self._entry_number(candidate) == hwnd:
                entry = candidate
                break
        if entry is None:
            return None, None, title
        entry_title = self._entry_title(entry)
        if entry_title is not None:
            title = entry_title
        ax_window = self._ax_window_for_cg_entry(entry, title)
        return ax_window, entry, title

    def _ax_window_for_cg_entry(self, entry, title):
        """The owning app's AX window for a live CG-list entry
        (title match, CG bounds as tiebreak, focused-window
        fallback), or None. Factored out of ``_resolve_ax_window``
        in 3c so the by-title resolution shares it: 3b resolves by
        hwnd, 3c by title, and both must reach the same AX window
        for the same entry. Never raises."""
        pid = self._entry_pid(entry)
        if pid is None:
            return None
        app_element = self._ax_element_for_pid(pid)
        if app_element is None:
            return None
        bounds_points = _rect_to_xywh(_window_info_value(
            entry, ("kCGWindowBounds", "Bounds")))
        err, ax_windows = self._ax_copy(
            app_element, self._ax_const("kAXWindowsAttribute"))
        candidates = []
        if err == 0 and ax_windows:
            try:
                candidates = list(ax_windows)
            except TypeError:
                candidates = []
        for candidate in candidates:
            err_t, candidate_title = self._ax_copy(
                candidate, self._ax_const("kAXTitleAttribute"))
            if err_t != 0 or candidate_title is None:
                continue
            if str(candidate_title) != title:
                continue
            if len(candidates) > 1 and bounds_points is not None:
                err_p, pos = self._ax_copy(
                    candidate, self._ax_const("kAXPositionAttribute"))
                err_s, size = self._ax_copy(
                    candidate, self._ax_const("kAXSizeAttribute"))
                point = self._ax_point(pos) if err_p == 0 else None
                extent = self._ax_point(size) if err_s == 0 else None
                if point is not None and extent is not None:
                    if not all(abs(a - b) <= 1.0 for a, b in zip(
                            (point[0], point[1], extent[0], extent[1]),
                            bounds_points)):
                        continue
            return candidate
        # Fallback: the focused window, when it is the one named.
        focused = self._ax_focused_window(app_element)
        if focused is not None:
            err_t, focused_title = self._ax_copy(
                focused, self._ax_const("kAXTitleAttribute"))
            if err_t == 0 and focused_title is not None \
                    and str(focused_title) == title:
                return focused
        return None

    def _dead_window_sentence(self, hwnd, title, verb):
        """The honest failure for a window that died between list
        and action — it names the window (title when known, else
        the window number) and says nothing was done."""
        if title:
            return (f"Window '{title}' (window {hwnd}) is no longer "
                    f"open, so it could not be {verb}.")
        return (f"Window {hwnd} is no longer open, so it could not "
                f"be {verb}.")

    def _unreachable_sentence(self, hwnd, title, verb):
        """The window is listed but no AX window matches it."""
        if title:
            return (f"Window '{title}' (window {hwnd}) could not be "
                    f"reached through Accessibility, so it could not "
                    f"be {verb} — nothing was changed.")
        return (f"Window {hwnd} could not be reached through "
                f"Accessibility, so it could not be {verb} — "
                "nothing was changed.")

    def focus_window(self, hwnd):
        """Focus a window by CG window number → the receipt
        string. Activates the owning app and raises the AX window,
        then verifies by reading the foreground back (mirror of
        the Windows focus read-back: a focus that did not land is
        reported, never claimed)."""
        undeliverable = self._ax_undeliverable()
        if undeliverable is not None:
            return undeliverable
        ax_window, _entry, title = self._resolve_ax_window(hwnd)
        if ax_window is None:
            if _entry is None:
                return self._dead_window_sentence(hwnd, title, "focused")
            return self._unreachable_sentence(hwnd, title, "focused")
        app = None
        pid = self._entry_pid(_entry)
        if pid is not None:
            for candidate in self._running_apps():
                candidate_pid = self._call_or_value(
                    candidate, "processIdentifier")
                if candidate_pid is not None \
                        and int(candidate_pid) == pid:
                    app = candidate
                    break
        activated = None
        if app is not None:
            # activateWithOptions_ takes the option flags, so it is
            # called directly (_call_or_value cannot pass args).
            try:
                activated = app.activateWithOptions_(
                    self._NS_ACTIVATE_IGNORING_OTHER_APPS)
            except Exception:  # noqa: BLE001 — activation is best-effort
                activated = None
        raise_err = self._ax_perform(
            ax_window, self._ax_const("kAXRaiseAction"))
        fg = self.foreground()
        if fg is not None:
            fg_hwnd = fg.get("hwnd")
            fg_title = fg.get("title")
            if fg_hwnd is not None:
                if int(fg_hwnd) == int(hwnd):
                    return f"Focused window: {title}"
                holder = f"'{fg_title}'" if fg_title else \
                    "another window"
                return (f"Focus was refused: '{title}' did not become "
                        f"the foreground window — focus is still on "
                        f"{holder}.")
            if fg_title is not None:
                if fg_title == title:
                    return f"Focused window: {title}"
                return (f"Focus was refused: '{title}' did not become "
                        f"the foreground window — focus is still on "
                        f"'{fg_title}'.")
        if activated is False and raise_err not in (0, None):
            return (f"Focus was refused: '{title}' could not be "
                    "activated, and the foreground window could not "
                    "be read back to confirm otherwise.")
        return f"Focused window: {title}"

    def minimize_window(self, hwnd):
        """Minimise a window by CG window number → the receipt
        string. Sets ``kAXMinimizedAttribute`` and verifies by
        reading it back (mirror of the Windows IsIconic check)."""
        undeliverable = self._ax_undeliverable()
        if undeliverable is not None:
            return undeliverable
        ax_window, _entry, title = self._resolve_ax_window(hwnd)
        if ax_window is None:
            if _entry is None:
                return self._dead_window_sentence(hwnd, title, "minimized")
            return self._unreachable_sentence(hwnd, title, "minimized")
        err = self._ax_set(ax_window,
                           self._ax_const("kAXMinimizedAttribute"), True)
        if err not in (0, None):
            return (f"Could not minimize '{title}' — Accessibility "
                    "reported an error, so the window was left "
                    "unchanged.")
        err_r, minimized = self._ax_copy(
            ax_window, self._ax_const("kAXMinimizedAttribute"))
        if err_r == 0 and minimized is False:
            return (f"Sent minimize to '{title}', but it does not "
                    "appear minimized.")
        return f"Minimized window: {title}"

    def maximize_window(self, hwnd):
        """Maximise a window by CG window number → the receipt
        string. macOS has no true maximise: the window is sized
        to the main display's bounds (restored from minimised
        first), and the receipt says exactly that. Verified by
        reading the position/size back."""
        undeliverable = self._ax_undeliverable()
        if undeliverable is not None:
            return undeliverable
        ax_window, _entry, title = self._resolve_ax_window(hwnd)
        if ax_window is None:
            if _entry is None:
                return self._dead_window_sentence(hwnd, title, "maximized")
            return self._unreachable_sentence(hwnd, title, "maximized")
        main = self._main_bounds_points()
        if main is None:
            return (f"Could not maximize '{title}' — the display "
                    "bounds could not be read, so nothing was "
                    "changed.")
        x, y, w, h = main
        # A minimised window will not take a new size until restored.
        self._ax_set(ax_window,
                     self._ax_const("kAXMinimizedAttribute"), False)
        err_p = self._ax_set(
            ax_window, self._ax_const("kAXPositionAttribute"), (x, y))
        err_s = self._ax_set(
            ax_window, self._ax_const("kAXSizeAttribute"), (w, h))
        if err_p not in (0, None) or err_s not in (0, None):
            return (f"Could not maximize '{title}' — Accessibility "
                    "reported an error, so the window was left "
                    "unchanged.")
        err_rp, pos = self._ax_copy(
            ax_window, self._ax_const("kAXPositionAttribute"))
        err_rs, size = self._ax_copy(
            ax_window, self._ax_const("kAXSizeAttribute"))
        point = self._ax_point(pos) if err_rp == 0 else None
        extent = self._ax_point(size) if err_rs == 0 else None
        if point is not None and extent is not None:
            if not all(abs(a - b) <= 1.0 for a, b in zip(
                    (point[0], point[1], extent[0], extent[1]),
                    (x, y, w, h))):
                return (f"Sent maximize to '{title}' (sized to the "
                        "display), but the window does not fill the "
                        "display.")
        return (f"Maximized window: {title} — sized to the display "
                "(macOS has no true maximise).")

    def move_window_to_display(self, title_substring, monitor_index):
        """Move a window (by title) onto a display, by number →
        the receipt string. Wave 4d (W-61).

        CHOSEN API (recorded — the plan's open question):
        Accessibility, not Quartz positioning and not a synthetic
        drag. Quartz can LIST windows and read display bounds
        (``list_displays``) but has no public call to move one —
        ``CGWindowList`` is read-only. A synthetic drag would
        place the window by guesswork, which the old refusal
        rightly rejected. So the move is
        ``AXUIElementSetAttributeValue(kAXPositionAttribute)``
        on the window resolved by title — the same attribute
        ``maximize_window`` already sets, through the same
        ``_ax_set`` seam — with the position read back and the
        window's centre checked against the target display, the
        way the Windows ``SetWindowPos`` leg verifies its move.
        The position is computed in top-left pixels (the
        display list's frame) and converted to Quartz points
        with the 3a helpers; the +40/+40 placement mirrors the
        Windows leg exactly, so the same tool behaves the same
        on both platforms.

        Display numbering is primary-first, then left-to-right
        (the Windows ``_monitor_rects`` convention) — the order
        ``list`` reports on macOS in the common case (the main
        display first). Whether system_profiler's order and this
        order agree on every arrangement is a field check
        (U-MAC-1): on a real multi-display Mac, 'list' and a
        move to each number must be compared.

        Requires the Accessibility grant (the trust gate); a
        window that cannot be resolved by title is refused, never
        guessed. Never raises. UNVERIFIED on a real Mac (U-MAC-1):
        the AX position-set shape is the same one
        ``maximize_window`` uses, but no live move has ever run
        from this code.
        """
        undeliverable = self._ax_undeliverable()
        if undeliverable is not None:
            return undeliverable
        needle = (title_substring or "").strip().lower()
        if not needle:
            return ("Moving a window needs part of its title, "
                    "e.g. 'Chrome'.")
        displays = self.list_displays()
        if not displays:
            return ("Could not move the window — the display list "
                    "could not be read, so nothing was changed.")
        ordered = sorted(displays, key=lambda d: (
            not d["primary"], d["left"], d["top"]))
        try:
            target_index = int(monitor_index)
        except (TypeError, ValueError):
            target_index = 0
        if target_index < 1 or target_index > len(ordered):
            return (f"There is no monitor {monitor_index} — this "
                    f"Mac has {len(ordered)} monitor(s). Use "
                    f"monitor_control 'list' to see them.")
        target = ordered[target_index - 1]
        windows = self.list_windows()
        exact = [(h, t) for h, t in windows
                 if str(t).strip().lower() == needle]
        matches = [(h, t) for h, t in windows
                   if needle in str(t).lower()]
        pool = exact or matches
        if not pool:
            return (f"No window found with title containing "
                    f"'{title_substring}'.")
        if len(pool) > 1:
            titles = "; ".join(f"'{t}'" for _h, t in pool[:8])
            extra = (f" (and {len(pool) - 8} more)"
                     if len(pool) > 8 else "")
            return (f"'{title_substring}' matches {len(pool)} "
                    f"windows: {titles}{extra}. Say the exact title "
                    f"so the wrong window is never moved.")
        hwnd, title = pool[0]
        ax_window, _entry, _t = self._resolve_ax_window(hwnd)
        if ax_window is None:
            if _entry is None:
                return self._dead_window_sentence(hwnd, title, "moved")
            return self._unreachable_sentence(hwnd, title, "moved")
        scale = self._main_scale() or 1.0
        main = self._main_bounds_points()
        if main is None:
            return (f"Could not move '{title}' — the display bounds "
                    "could not be read, so nothing was changed.")
        err_s, size = self._ax_copy(
            ax_window, self._ax_const("kAXSizeAttribute"))
        extent = self._ax_point(size) if err_s == 0 else None
        if extent is None:
            return (f"Could not move '{title}' — its size could not "
                    "be read, so nothing was changed.")
        width_px = points_to_pixels(extent[0], scale)
        height_px = points_to_pixels(extent[1], scale)
        x = target["left"] + 40
        y = target["top"] + 40
        if width_px >= target["width"]:
            x = target["left"]
        if height_px >= target["height"]:
            y = target["top"]
        point = pixels_point_to_quartz(x, y, main[3], scale)
        if point is None:
            return (f"Could not move '{title}' — the target position "
                    "could not be converted, so nothing was changed.")
        # A minimised window will not take a new position until
        # restored (same as maximize_window).
        self._ax_set(ax_window,
                     self._ax_const("kAXMinimizedAttribute"), False)
        err_p = self._ax_set(
            ax_window, self._ax_const("kAXPositionAttribute"), point)
        if err_p not in (0, None):
            return (f"Could not move '{title}' — Accessibility "
                    "reported an error, so the window was left "
                    "unchanged.")
        err_rp, pos = self._ax_copy(
            ax_window, self._ax_const("kAXPositionAttribute"))
        read_back = self._ax_point(pos) if err_rp == 0 else None
        if read_back is None:
            return (f"Sent move to '{title}' (monitor "
                    f"{target_index}), but its position could not be "
                    "read back — the move is unconfirmed.")
        left_px = int(round(read_back[0] * scale))
        top_px = int(round((float(main[3]) - read_back[1]) * scale))
        cx = left_px + width_px // 2
        cy = top_px + height_px // 2
        if not (target["left"] <= cx
                < target["left"] + target["width"]
                and target["top"] <= cy
                < target["top"] + target["height"]):
            return (f"I asked macOS to move '{title}' to monitor "
                    f"{target_index}, but it actually sits at "
                    f"({left_px}, {top_px}), which is not on that "
                    f"screen — the move did not take.")
        return (f"Moved '{title}' to monitor {target_index} "
                f"({target['width']}×{target['height']}) — "
                "confirmed by reading its position back.")

    def _window_still_listed(self, hwnd):
        """True when a CG window number is still in the live list."""
        try:
            hwnd = int(hwnd)
        except (TypeError, ValueError):
            return False
        for entry in self._window_list_entries():
            if self._entry_number(entry) == hwnd:
                return True
        return False

    def close_window(self, hwnd):
        """Close a window by CG window number → the receipt string.
        Presses the window's AX close button, then polls the live
        window list — a close request is not a close (mirror of
        the Windows WM_CLOSE poll)."""
        undeliverable = self._ax_undeliverable()
        if undeliverable is not None:
            return undeliverable
        ax_window, _entry, title = self._resolve_ax_window(hwnd)
        if ax_window is None:
            if _entry is None:
                return self._dead_window_sentence(hwnd, title, "closed")
            return self._unreachable_sentence(hwnd, title, "closed")
        err, button = self._ax_copy(
            ax_window, self._ax_const("kAXCloseButtonAttribute"))
        if err != 0 or button is None:
            return (f"Window '{title}' has no close button VYUK can "
                    "press, so it was left open.")
        press_err = self._ax_perform(
            button, self._ax_const("kAXPressAction"))
        if press_err not in (0, None):
            return (f"Could not close '{title}' — Accessibility "
                    "reported an error, so the window was left open.")
        for _ in range(6):
            if not self._window_still_listed(hwnd):
                return f"Closed window: {title}"
            time.sleep(0.05)
        return (f"Sent close request to window: {title} — it is "
                "still open, so the app may be asking about unsaved "
                "changes.")

    def terminate_application(self, name):
        """Terminate running applications by name → the count
        closed. Matches case-insensitively on the localised name
        (substring, the same contract as the Windows
        close_application) and counts only apps that are actually
        gone from ``runningApplications`` afterwards — a terminate
        request is not a termination."""
        needle = (name or "").strip().lower()
        if not needle:
            return 0
        matches = []
        for app in self._running_apps():
            app_name = self._call_or_value(app, "localizedName")
            bundle = self._call_or_value(app, "bundleIdentifier")
            haystacks = [str(v).lower() for v in (app_name, bundle)
                         if v]
            if any(needle in hay for hay in haystacks):
                matches.append(app)
        if not matches:
            return 0
        for app in matches:
            try:
                self._call_or_value(app, "terminate")
            except Exception:  # noqa: BLE001 — the re-list is the verdict
                pass
        remaining_pids = set()
        for app in self._running_apps():
            pid = self._call_or_value(app, "processIdentifier")
            if pid is not None:
                try:
                    remaining_pids.add(int(pid))
                except (TypeError, ValueError):
                    pass
        closed = 0
        for app in matches:
            pid = self._call_or_value(app, "processIdentifier")
            if pid is None:
                continue
            try:
                if int(pid) not in remaining_pids:
                    closed += 1
            except (TypeError, ValueError):
                continue
        return closed

    def windows(self, method, *args, **kw):
        """The ``_os_windows`` seam: ``(handled, result)``.

        ``list_windows`` → ``[(hwnd, title)]``;
        ``list_windows_rects`` → ``[(hwnd, title, left, top,
        right, bottom)]`` in true pixels (Phase 4b);
        ``foreground`` →
        the foreground dict or None; ``screen_size`` → ``(w, h)``
        pixels; ``displays`` → the Phase 4a display list (true
        pixels, top-left origin); ``move_window`` takes a title
        substring + 1-based display number and returns the
        receipt string (Wave 4d, W-61 — Accessibility position
        set, verified by read-back); ``focus``/``minimize``/``maximize``/``close`` take
        the hwnd and return the receipt string; ``terminate``
        takes the app name and returns the count closed. Unknown
        methods are unhandled (``(False, None)``) so the caller
        falls through to the honest unavailable sentence. Reads
        work without the Accessibility grant; the acting methods
        refuse undeliverable when untrusted."""
        method = (method or "").strip()
        if method == "list_windows":
            return True, self.list_windows()
        if method == "list_windows_rects":
            return True, self.list_windows_rects()
        if method == "displays":
            return True, self.list_displays()
        if method == "foreground":
            return True, self.foreground()
        if method == "screen_size":
            return True, self.screen_size()
        if method == "terminate":
            name = args[0] if args else kw.get("name", "")
            return True, self.terminate_application(name)
        if method == "move_window":
            # Wave 4d (W-61): title substring + 1-based display
            # number — unlike the hwnd actions above.
            title = args[0] if args else kw.get("title_substring", "")
            index = (args[1] if len(args) > 1
                     else kw.get("monitor_index", 0))
            return True, self.move_window_to_display(title, index)
        actions = {
            "focus": self.focus_window,
            "minimize": self.minimize_window,
            "maximize": self.maximize_window,
            "close": self.close_window,
        }
        if method in actions:
            hwnd = args[0] if args else kw.get("hwnd")
            return True, actions[method](hwnd)
        return False, None

    # -- accessibility (Phase 3c) -------------------------------------
    #
    # AXUIElement tree / find / click / set_value / focused /
    # element_at, behind MacBackend._os_a11y. Element dicts use the
    # _common.py shape exactly ({"name", "class_name",
    # "control_type", "rect" top-left pixels, "enabled",
    # "visible", "is_password", "value", "children"}); the only
    # extra key is "truncated": True on the ROOT dict when the
    # walk itself hit the depth/node cap, so a caller that reads
    # the dict (not just the mixin's text) can see the tree was
    # cut short.
    #
    # Trust: AX reads need the Accessibility grant too — unlike
    # 3b windows, where listing/foreground still worked
    # untrusted, EVERY a11y method refuses (False, None) when
    # AXIsProcessTrusted is False. The backend phrases the
    # unavailable sentence, which names the Settings path when
    # the refusal is the trust gate (MacBackend._a11y_unavailable
    # reads this provider's _ax_undeliverable wording).
    #
    # Click / set_value resolve an element dict back to a live AX
    # element through the provider's _a11y_live record: id(dict)
    # -> {"dict", "element", "window_title", "role",
    # "description"}. The dict itself is held strongly in the
    # record, so the id cannot be recycled while the record
    # lives; the table is capped at 300 entries (oldest dropped).
    # When the stored element's action fails, the window is
    # walked again and matched on (role, name, rect) — an element
    # may have moved or died, and a click must never land at
    # stale coordinates: re-resolution failure is (False, None),
    # never a click at the old rect.
    #
    # set_value sets kAXValueAttribute first. When the element
    # does not support it, 3d's focus-and-type fallback runs:
    # focus the field (kAXFocusedAttribute), select all (Cmd+A)
    # so the typed text REPLACES the old value, and type the
    # payload through the input engine. The typed text is never
    # logged or echoed anywhere here.
    #
    # All methods here never raise — failures are honest return
    # values. The AX call shapes (AXUIElementCopyAttributeValue
    # returning (error, value), AXUIElementCopyElementAtPosition
    # returning (error, element), position/size as (x, y) tuples)
    # are the documented pyobjc bindings — UNVERIFIED against a
    # real Mac (D-MAC-6).

    # Find results are capped at 50 dicts (the mixin caps its own
    # rendering separately); the walk caps are depth <= 8 and
    # nodes <= 300, the same caps the mixin enforces.
    _A11Y_FIND_CAP = 50
    _A11Y_LIVE_CAP = 300

    def _ax_system_wide(self):
        """``AXUIElementCreateSystemWide()``, or None when the
        AX API is unavailable."""
        services = self._ax_services()
        if services is None:
            return None
        fn = getattr(services, "AXUIElementCreateSystemWide", None)
        if fn is None:
            return None
        try:
            return fn()
        except Exception:  # noqa: BLE001 — no system-wide element
            return None

    def _ax_element_at_position(self, element, x, y):
        """``AXUIElementCopyElementAtPosition`` → the element at
        the AX point, or None. The tuple and bare-value shapes
        are both read defensively, like ``_ax_copy``."""
        services = self._ax_services()
        if services is None or element is None:
            return None
        fn = getattr(services, "AXUIElementCopyElementAtPosition",
                     None)
        if fn is None:
            return None
        try:
            result = fn(element, x, y)
        except Exception:  # noqa: BLE001 — no element at the point
            return None
        if isinstance(result, tuple) and len(result) == 2 \
                and isinstance(result[0], int):
            return result[1] if result[0] == 0 else None
        return result

    def ax_password_verdict(self, element):
        """True / False / None for a LIVE AX element object: its
        role via ``kAXRoleAttribute``. ``AXSecureTextField`` →
        True; a readable non-secure role → False; an unreadable
        role → None (UNKNOWN, never False). Used by
        ``MacBackend._password_verdict`` for real AX elements
        passed outside the dict seam. Never raises."""
        if element is None:
            return None
        try:
            err, role = self._ax_copy(
                element, self._ax_const("kAXRoleAttribute"))
        except Exception:  # noqa: BLE001 — unreadable role is unknown
            return None
        if err != 0 or role is None:
            return None
        return str(role) == "AXSecureTextField"

    def _resolve_ax_window_for_title(self, window_title):
        """The AX window for a title: the foreground window's
        focused AX window when ``window_title`` is "", else the
        window whose CG-list title matches. Exact match wins; a
        single substring match is accepted; no match or an
        ambiguous match (several windows with the title) → None,
        so the mixin phrases "could not connect to the target
        window". Shares ``_ax_window_for_cg_entry`` with 3b's
        by-hwnd resolution. Never raises.

        Only on-screen windows are resolvable by title (the CG
        list is the on-screen list): a minimised window can still
        be reached as the foreground window (title ""), but not
        by name — a known limitation, recorded here."""
        try:
            title = (window_title or "").strip()
            if not title:
                app = self._frontmost_app()
                if app is None:
                    return None
                pid = self._call_or_value(app, "processIdentifier")
                if pid is None:
                    return None
                app_element = self._ax_element_for_pid(int(pid))
                if app_element is None:
                    return None
                return self._ax_focused_window(app_element)
            windows = self.list_windows()
            exact = [hwnd for hwnd, t in windows if t == title]
            if len(exact) > 1:
                return None  # ambiguous — never guess a window
            if len(exact) == 1:
                ax_window, _entry, _t = self._resolve_ax_window(
                    exact[0])
                return ax_window
            needle = title.lower()
            partial = [hwnd for hwnd, t in windows
                       if needle in t.lower()]
            if len(partial) != 1:
                return None  # none, or ambiguous
            ax_window, _entry, _t = self._resolve_ax_window(
                partial[0])
            return ax_window
        except Exception:  # noqa: BLE001 — unresolvable window
            return None

    def _ax_element_rect_pixels(self, element):
        """An AX element's ``(left, top, right, bottom)`` top-left
        pixels from its ``kAXPositionAttribute`` /
        ``kAXSizeAttribute`` (points, converted with the 3a
        geometry helpers), or ``(0, 0, 0, 0)`` when the position,
        size or display geometry cannot be read — a zero-size
        rect, which the mixin treats as unclickable rather than
        inventing a position. Never raises."""
        try:
            main = self._main_bounds_points()
            if main is None:
                return (0, 0, 0, 0)
            scale = self._main_scale() or 1.0
            err_p, pos = self._ax_copy(
                element, self._ax_const("kAXPositionAttribute"))
            err_s, size = self._ax_copy(
                element, self._ax_const("kAXSizeAttribute"))
            point = self._ax_point(pos) if err_p == 0 else None
            extent = self._ax_point(size) if err_s == 0 else None
            if point is None or extent is None:
                return (0, 0, 0, 0)
            rect = quartz_rect_to_pixels(
                (point[0], point[1], extent[0], extent[1]),
                main[3], scale)
            return rect if rect is not None else (0, 0, 0, 0)
        except Exception:  # noqa: BLE001 — unreadable geometry
            return (0, 0, 0, 0)

    def _ax_register_live(self, node, element, window_title, role,
                          description):
        """Record a dict → live AX element mapping for click /
        set_value re-resolution (see the section header). The
        dict is held strongly so its id cannot be recycled;
        the table is capped at ``_A11Y_LIVE_CAP`` entries."""
        self._a11y_live[id(node)] = {
            "dict": node, "element": element,
            "window_title": window_title, "role": role,
            "description": description,
        }
        while len(self._a11y_live) > self._A11Y_LIVE_CAP:
            self._a11y_live.pop(next(iter(self._a11y_live)))

    def _ax_walk_node(self, element, depth, max_depth, max_nodes,
                      state, nodes, window_title):
        """One AX element → its element dict (``None`` when the
        node cap is already hit), appending a ``{"dict",
        "element", "role", "description"}`` record per node to
        ``nodes`` in tree order. ``state`` carries the node count
        and whether the walk was cut short by a cap."""
        if element is None:
            return None
        if state["count"] >= max_nodes:
            state["truncated"] = True
            return None
        state["count"] += 1
        err_r, role = self._ax_copy(
            element, self._ax_const("kAXRoleAttribute"))
        raw_role = str(role) if err_r == 0 and role is not None \
            else None
        name = ""
        description = ""
        err_t, title = self._ax_copy(
            element, self._ax_const("kAXTitleAttribute"))
        if err_t == 0 and title is not None and str(title):
            name = str(title)
        err_d, desc = self._ax_copy(
            element, self._ax_const("kAXDescriptionAttribute"))
        if err_d == 0 and desc is not None:
            description = str(desc)
        if not name:
            # Title else description else "" — never None: the
            # mixin does node.get("name") or "(unnamed)".
            name = description
        if raw_role is None:
            control_type = ""
            is_password = None  # role unreadable → UNKNOWN
        else:
            control_type = self._AX_ROLE_MAP.get(raw_role, raw_role)
            is_password = raw_role == "AXSecureTextField"
        err_e, enabled = self._ax_copy(
            element, self._ax_const("kAXEnabledAttribute"))
        # Unknown state reads as usable (the mixin contract).
        enabled = True if err_e != 0 else bool(enabled)
        err_h, hidden = self._ax_copy(
            element, self._ax_const("kAXHiddenAttribute"))
        visible = True if err_h != 0 else not bool(hidden)
        err_v, value = self._ax_copy(
            element, self._ax_const("kAXValueAttribute"))
        value = str(value) if err_v == 0 and isinstance(value, str) \
            else ""
        node = {"name": name, "class_name": raw_role or "",
                "control_type": control_type,
                "rect": self._ax_element_rect_pixels(element),
                "enabled": enabled, "visible": visible,
                "is_password": is_password, "value": value,
                "children": []}
        nodes.append({"dict": node, "element": element,
                      "role": raw_role, "description": description})
        self._ax_register_live(node, element, window_title,
                               raw_role, description)
        children = []
        err_c, raw_children = self._ax_copy(
            element, self._ax_const("kAXChildrenAttribute"))
        child_list = []
        if err_c == 0 and raw_children:
            try:
                child_list = list(raw_children)
            except TypeError:
                child_list = []
        if depth < max_depth:
            for child in child_list:
                child_node = self._ax_walk_node(
                    child, depth + 1, max_depth, max_nodes, state,
                    nodes, window_title)
                if child_node is not None:
                    children.append(child_node)
        elif child_list:
            # At the depth cap with children below: the tree was
            # cut short, and the mixin must not conclude a control
            # is absent from this window.
            state["truncated"] = True
        node["children"] = children
        return node

    def _walk_ax_tree(self, element, window_title, max_depth=8,
                      max_nodes=300):
        """``(root_dict_or_None, nodes, truncated)`` for an AX
        element: the recursive ``kAXChildrenAttribute`` walk with
        the depth/node caps, ``nodes`` in tree order. Truncation
        is marked on the root dict (``"truncated": True``) as
        well as returned. Never raises."""
        try:
            max_depth = max(0, min(int(max_depth), 8))
        except (TypeError, ValueError):
            max_depth = 8
        try:
            max_nodes = max(1, min(int(max_nodes), 300))
        except (TypeError, ValueError):
            max_nodes = 300
        state = {"count": 0, "truncated": False}
        nodes: list = []
        try:
            root = self._ax_walk_node(element, 0, max_depth,
                                      max_nodes, state, nodes,
                                      window_title)
        except Exception:  # noqa: BLE001 — an unreadable tree refuses
            return None, [], False
        if root is not None and state["truncated"]:
            root["truncated"] = True
        return root, nodes, state["truncated"]

    def a11y_tree(self, window_title, max_depth=8, max_nodes=300):
        """``(True, root_dict | None)``: the target window's
        control tree, or None when the window cannot be resolved
        (missing / ambiguous title)."""
        ax_window = self._resolve_ax_window_for_title(window_title)
        if ax_window is None:
            return True, None
        root, _nodes, _truncated = self._walk_ax_tree(
            ax_window, window_title, max_depth, max_nodes)
        return True, root

    def a11y_find(self, window_title, name, control_type=""):
        """``(True, [element dict, ...] | None)``: controls whose
        name — or description as fallback — contains ``name``
        (case-insensitive substring), filtered by control_type
        when given (matched against the mapped Windows-style type
        AND the raw AX role). None when the window cannot be
        resolved; [] when nothing matches. At most
        ``_A11Y_FIND_CAP`` dicts are returned, in tree order."""
        ax_window = self._resolve_ax_window_for_title(window_title)
        if ax_window is None:
            return True, None
        _root, nodes, _truncated = self._walk_ax_tree(
            ax_window, window_title)
        needle = (name or "").strip().lower()
        wanted = (control_type or "").strip().lower()
        found = []
        for record in nodes:
            node = record["dict"]
            haystacks = [node.get("name") or "",
                         record["description"] or ""]
            if needle and not any(needle in hay.lower()
                                  for hay in haystacks):
                continue
            if wanted:
                mapped = (node.get("control_type") or "").lower()
                raw = (record["role"] or "").lower()
                if wanted not in (mapped, raw):
                    continue
            found.append(node)
            if len(found) >= self._A11Y_FIND_CAP:
                break
        return True, found

    def _reresolve_ax_element(self, record):
        """Walk the record's window again and return the live AX
        element matching ``(role, name, rect)``, or None. The
        stored element may have moved or died between find and
        action — this is the only re-resolution path, and a miss
        refuses rather than acting at stale coordinates. The
        record's stored element is updated on a hit."""
        node = record["dict"]
        ax_window = self._resolve_ax_window_for_title(
            record["window_title"])
        if ax_window is None:
            return None
        _root, nodes, _truncated = self._walk_ax_tree(
            ax_window, record["window_title"])
        want_role = record["role"]
        want_name = node.get("name") or ""
        want_rect = node.get("rect")
        for candidate in nodes:
            if candidate["role"] != want_role:
                continue
            if (candidate["dict"].get("name") or "") != want_name:
                continue
            if candidate["dict"].get("rect") != want_rect:
                continue
            record["element"] = candidate["element"]
            return candidate["element"]
        return None

    def a11y_click(self, element_dict):
        """``(True, None)`` when ``kAXPressAction`` succeeded on
        the element's live AX element (or on its re-resolved
        replacement), else ``(False, None)`` — the mixin then
        phrases the a11y-unavailable sentence. A pressed button's
        title/value change is NOT treated as a success signal
        (it is not a reliable one); the action call's own result
        is the verdict."""
        if not isinstance(element_dict, dict):
            return False, None
        record = self._a11y_live.get(id(element_dict))
        if record is None:
            return False, None
        element = record["element"]
        if element is not None:
            err = self._ax_perform(
                element, self._ax_const("kAXPressAction"))
            if err in (0, None):
                return True, None
        fresh = self._reresolve_ax_element(record)
        if fresh is None:
            return False, None
        err = self._ax_perform(
            fresh, self._ax_const("kAXPressAction"))
        return (True, None) if err in (0, None) else (False, None)

    def a11y_set_value(self, element_dict, payload):
        """``(True, None)`` when ``kAXValueAttribute`` was set (or
        the 3d focus-and-type fallback typed the payload),
        else ``(False, None)``. The fallback runs only when the
        value attribute is unsupported on every live candidate:
        focus the field (``kAXFocusedAttribute``), select all
        (Cmd+A) so the typed text REPLACES the old value — the
        mixin composes the payload for both clear_first shapes,
        so select-all + type matches the value-attribute contract
        either way — then type the payload through the input
        engine (which re-checks the trust gate and the password
        gate on the newly focused field). It refuses when the
        field cannot be focused, the select-all cannot be sent,
        or the typing fails, and when the payload is empty
        (typing nothing cannot replace a value). A partial type
        never retries on another candidate — that would type the
        text twice."""
        if not isinstance(element_dict, dict):
            return False, None
        record = self._a11y_live.get(id(element_dict))
        if record is None:
            return False, None
        element = record["element"]
        if element is not None:
            err = self._ax_set(
                element, self._ax_const("kAXValueAttribute"), payload)
            if err in (0, None):
                return True, None
        fresh = self._reresolve_ax_element(record)
        if fresh is not None:
            err = self._ax_set(
                fresh, self._ax_const("kAXValueAttribute"), payload)
            if err in (0, None):
                return True, None
        if not payload:
            return False, None
        candidates = []
        for candidate in (element, fresh):
            if candidate is not None \
                    and candidate not in candidates:
                candidates.append(candidate)
        for candidate in candidates:
            focus_err = self._ax_set(
                candidate, self._ax_const("kAXFocusedAttribute"), True)
            if focus_err not in (0, None):
                continue
            select_ok, _receipt = self._press_hotkey_impl("cmd+a")
            if not select_ok:
                continue
            typed_ok, _receipt = self._type_text_impl(payload)
            if typed_ok:
                return True, None
            return False, None
        return False, None

    def a11y_focused(self):
        """``(True, element dict | None)``: the system-wide
        focused element (``kAXFocusedUIElementAttribute``), or
        None when there is none or it cannot be read."""
        syswide = self._ax_system_wide()
        if syswide is None:
            return True, None
        err, element = self._ax_copy(
            syswide, self._ax_const("kAXFocusedUIElementAttribute"))
        if err != 0 or element is None:
            return True, None
        root, _nodes, _truncated = self._walk_ax_tree(element, "")
        return True, root

    def a11y_element_at(self, x, y):
        """``(True, element dict | None)``: the element at the
        top-left-pixel point, converted to AX points (flip-Y +
        scale, the 3a helpers in reverse) for
        ``AXUIElementCopyElementAtPosition``. None when nothing
        is there or the point cannot be converted."""
        try:
            px, py = int(x), int(y)
        except (TypeError, ValueError):
            return True, None
        main = self._main_bounds_points()
        if main is None:
            return True, None
        scale = self._main_scale() or 1.0
        point = pixels_point_to_quartz(px, py, main[3], scale)
        if point is None:
            return True, None
        syswide = self._ax_system_wide()
        if syswide is None:
            return True, None
        element = self._ax_element_at_position(syswide, point[0],
                                               point[1])
        if element is None:
            return True, None
        root, _nodes, _truncated = self._walk_ax_tree(element, "")
        return True, root

    def a11y(self, method, *args, **kw):
        """The ``_os_a11y`` seam: ``(handled, result)``.

        ``tree`` → the root element dict or None; ``find`` → the
        matching dicts (at most 50) or None when the window cannot
        be resolved; ``click`` / ``set_value`` → ``(True, None)``
        on success; ``focused`` / ``element_at`` → the element
        dict or None. Unknown methods are unhandled
        ``(False, None)``. Frameworks absent → ``(False, None)``;
        Accessibility untrusted → ``(False, None)`` for ALL six
        methods (AX reads need the grant too — unlike 3b windows,
        where reads still worked). Never raises."""
        method = (method or "").strip()
        if method not in ("tree", "find", "click", "set_value",
                          "focused", "element_at"):
            return False, None
        available, _reason = self.frameworks_available()
        if not available:
            return False, None
        if self._ax_trusted() is False:
            return False, None
        try:
            if method == "tree":
                title = args[0] if args else kw.get("window_title", "")
                return self.a11y_tree(title)
            if method == "find":
                title = args[0] if args else kw.get("window_title", "")
                name = args[1] if len(args) > 1 else kw.get("name", "")
                ctype = args[2] if len(args) > 2 else kw.get(
                    "control_type", "")
                return self.a11y_find(title, name, ctype)
            if method == "click":
                element = args[0] if args else kw.get("element_dict")
                return self.a11y_click(element)
            if method == "set_value":
                element = args[0] if args else kw.get("element_dict")
                payload = args[1] if len(args) > 1 else kw.get(
                    "payload", "")
                return self.a11y_set_value(element, payload)
            if method == "focused":
                return self.a11y_focused()
            if method == "element_at":
                x = args[0] if args else kw.get("x")
                y = args[1] if len(args) > 1 else kw.get("y")
                return self.a11y_element_at(x, y)
        except Exception:  # noqa: BLE001 — an a11y failure refuses
            return False, None
        return False, None

    # -- input (Phase 3d) -------------------------------------------
    #
    # Quartz Event Services (CGEvent) keyboard/mouse injection,
    # behind MacBackend._os_input. The individual ``input_*``
    # methods return receipt STRINGS (the mixin returns the
    # dispatcher's result directly as the tool receipt); the
    # ``input()`` dispatcher wraps them as ``(handled, receipt)``.
    # The private ``_type_text_impl`` / ``_press_hotkey_impl``
    # return ``(ok, receipt)`` so the a11y ``set_value`` fallback
    # can tell a delivered type from a refused one.
    #
    # Coordinates arriving here are already true pixels (the
    # mixin fences + converts norm1000). Every mouse event
    # converts pixels → Quartz points with the 3a helpers
    # (flip-Y about the main display's top edge + the main
    # display's backing scale) — the same approximation as the
    # screenshot/windows seams: mixed-scale multi-display setups
    # use the main display's scale. ``cursor_position`` converts
    # back the same way; the conversion is pinned by a test at
    # scale 2.0.
    #
    # Trust: every injecting method gates on ``AXIsProcessTrusted``
    # FIRST — macOS silently drops injected input without the
    # Accessibility grant, so an untrusted process gets the
    # undeliverable sentence (handled=True, so it never falls
    # through to the generic unavailable sentence) instead of a
    # claimed delivery. When the probe itself is unavailable
    # (unknown trust) the gate FAILS CLOSED with a sentence that
    # says the grant could not be verified — unlike the a11y seam,
    # which proceeds on unknown trust and lets the action's own
    # result be the verdict, input never risks a silent drop.
    # ``cursor_position`` is a read, not an injection, so it is
    # not gated (like 3b's list/foreground reads).
    #
    # Typing uses ``CGEventKeyboardSetUnicodeString`` — one
    # down/up pair per character — never a VK-code table: the
    # Windows VK fallback table has no macOS analogue, and the
    # character travels in the Unicode string (the keycode on
    # those events is 0, a placeholder). Hotkeys need real
    # keycodes (the OS derives a shortcut from keycode + flags,
    # not from the Unicode string), so named keys and a–z/0–9/
    # punctuation resolve through the US ANSI ``kVK`` table
    # below; a single character with no US keycode (e.g. '€')
    # falls through to the Unicode-string event. The US-layout
    # assumption is UNVERIFIED on a real Mac (D-MAC-6). "ctrl"
    # is the Control key and "cmd" is Command — mapped
    # explicitly, never conflated.
    #
    # Every pressed key is released in a ``finally``, even on
    # mid-combo failure (a stuck modifier is a user-visible
    # injury): press is down-all-modifiers, down/up the key,
    # up-all-modifiers in reverse, with the ups in a finally.
    # Drag holds the button across stepped moves and releases it
    # in a ``finally``, including on takeover abort.
    #
    # Takeover guard (best-effort approximation of the Windows
    # gesture guard): a glide samples the cursor before each
    # step and aborts — reporting honestly where it stopped —
    # when the cursor moved somewhere the glide's own events did
    # not put it. When the cursor position cannot be read at all
    # the guard cannot run: a move posts a single event and says
    # so in its docstring, a mid-glide read failure aborts.
    #
    # All methods here never raise — failures are honest return
    # values (a receipt sentence, or ``(False, None)`` from the
    # dispatcher). The CGEvent call shapes are the documented
    # pyobjc bindings — UNVERIFIED against a real Mac (D-MAC-6).

    # Quartz event constants (CGEventTypes.h / CGEvent.h) — the
    # documented literals, used when the binding omits the name.
    _CG_HID_EVENT_TAP = 0
    _CG_EVENT_LEFT_MOUSE_DOWN = 1
    _CG_EVENT_LEFT_MOUSE_UP = 2
    _CG_EVENT_RIGHT_MOUSE_DOWN = 3
    _CG_EVENT_RIGHT_MOUSE_UP = 4
    _CG_EVENT_MOUSE_MOVED = 5
    _CG_EVENT_LEFT_MOUSE_DRAGGED = 6
    _CG_EVENT_RIGHT_MOUSE_DRAGGED = 7
    _CG_EVENT_OTHER_MOUSE_DOWN = 25
    _CG_EVENT_OTHER_MOUSE_UP = 26
    _CG_EVENT_OTHER_MOUSE_DRAGGED = 27
    _CG_MOUSE_BUTTON_LEFT = 0
    _CG_MOUSE_BUTTON_RIGHT = 1
    _CG_MOUSE_BUTTON_CENTER = 2
    _CG_SCROLL_UNIT_LINE = 0
    _CG_FLAG_SHIFT = 1 << 17
    _CG_FLAG_CONTROL = 1 << 18
    _CG_FLAG_ALTERNATE = 1 << 19
    _CG_FLAG_COMMAND = 1 << 20

    # Modifier keycodes (left-hand keys, HIToolbox/Events.h).
    _INPUT_MODIFIERS = {
        "shift": ("shift", _CG_FLAG_SHIFT, 56),
        "ctrl": ("control", _CG_FLAG_CONTROL, 59),
        "control": ("control", _CG_FLAG_CONTROL, 59),
        "cmd": ("command", _CG_FLAG_COMMAND, 55),
        "command": ("command", _CG_FLAG_COMMAND, 55),
        "super": ("command", _CG_FLAG_COMMAND, 55),
        "win": ("command", _CG_FLAG_COMMAND, 55),
        "windows": ("command", _CG_FLAG_COMMAND, 55),
        "alt": ("option", _CG_FLAG_ALTERNATE, 58),
        "option": ("option", _CG_FLAG_ALTERNATE, 58),
    }

    # Key name → CGKeyCode (kVK values, HIToolbox/Events.h).
    # "delete" is the key labelled Delete on a Mac keyboard (⌫,
    # backspace); forward delete is 117 ("forwarddelete"). The
    # a–z/0–9/punctuation rows are the US ANSI layout — a combo
    # needs a real keycode, so letters resolve here, never
    # through the Unicode path. UNVERIFIED on a real Mac.
    _KEYCODE_MAP = {
        "return": 36, "enter": 36, "tab": 48, "space": 49,
        "escape": 53, "esc": 53, "backspace": 51,
        "delete": 51, "del": 51, "forwarddelete": 117,
        "forward_delete": 117, "up": 126, "down": 125,
        "left": 123, "right": 124, "home": 115, "end": 119,
        "pageup": 116, "page_up": 116, "pagedown": 121,
        "page_down": 121,
        "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96,
        "f6": 97, "f7": 98, "f8": 100, "f9": 101, "f10": 109,
        "f11": 103, "f12": 111,
        "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6,
        "x": 7, "c": 8, "v": 9, "b": 11, "q": 12, "w": 13,
        "e": 14, "r": 15, "y": 16, "t": 17, "1": 18, "2": 19,
        "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25,
        "7": 26, "-": 27, "8": 28, "0": 29, "]": 30, "o": 31,
        "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38,
        "'": 39, "k": 40, ";": 41, "\\": 42, ",": 43, "/": 44,
        "n": 45, "m": 46, ".": 47, "`": 50,
    }

    # Glide shape: the mixin passes no duration to _os_input, so
    # the 0.6s Windows duration is a fixed step count here (10
    # steps × 0.05s ≈ 0.5s). Tests set the instance attributes
    # to 0 steps-sleep / fewer steps for speed and determinism.
    _INPUT_GLIDE_STEPS = 10
    _INPUT_GLIDE_STEP_SLEEP = 0.05
    _INPUT_TAKEOVER_TOLERANCE_PX = 2

    # The CGEvent functions the input engine needs. A Quartz
    # without them is not an input engine: the dispatcher reports
    # the seam unavailable ((False, None)) — so the caller
    # phrases the honest unavailable sentence — rather than a
    # failed delivery. Quartz on a real Mac provides all of them;
    # the check exists for incomplete bindings (and for the 3a/3b/
    # 3c fakes, which never provided a CGEvent API because input
    # was unwired when they were written).
    _INPUT_API_FUNCTIONS = (
        "CGEventCreateKeyboardEvent",
        "CGEventKeyboardSetUnicodeString",
        "CGEventSetFlags",
        "CGEventPost",
        "CGEventCreateMouseEvent",
        "CGEventCreateScrollWheelEvent",
        "CGEventCreate",
        "CGEventGetLocation",
    )

    def _input_api_available(self):
        """True when Quartz provides the CGEvent input API."""
        quartz = self._quartz()
        if quartz is None:
            return False
        return all(callable(getattr(quartz, name, None))
                   for name in self._INPUT_API_FUNCTIONS)

    def _input_undeliverable(self):
        """The undeliverable sentence when input must not be
        sent, else None. Untrusted → the trust sentence (with
        the exact Settings path); probe unavailable → the
        fail-closed sentence (the grant could not be verified,
        so nothing is sent rather than risk silently dropped
        input)."""
        trusted = self._ax_trusted()
        if trusted is True:
            return None
        settings = "System Settings → Privacy & Security → Accessibility"
        if trusted is False:
            return ("Input isn't available on this macOS system — the "
                    "Accessibility permission is not granted, so nothing "
                    f"was sent — open {settings} and turn on VYUK.")
        return ("Input isn't available on this macOS system — the "
                "Accessibility permission could not be verified (the "
                "trust probe is unavailable), so nothing was sent rather "
                f"than risk silently dropped input. Open {settings} and "
                "turn on VYUK.")

    def _post_event(self, event):
        """``CGEventPost(kCGHIDEventTap, event)``. Raises
        ``RuntimeError`` when Quartz or the post API is missing."""
        quartz = self._quartz()
        if quartz is None:
            raise RuntimeError(
                "Quartz is unavailable, so no input event could be "
                "posted.")
        post = getattr(quartz, "CGEventPost", None)
        if post is None:
            raise RuntimeError(
                "CGEventPost is unavailable in Quartz, so no input "
                "event could be posted.")
        tap = self._quartz_const("kCGHIDEventTap",
                                 self._CG_HID_EVENT_TAP)
        post(tap, event)

    def _key_event(self, keycode, down, flags=0):
        """Create + post one keyboard event for a keycode (down
        or up), carrying ``flags``. Raises ``RuntimeError`` when
        the API is missing."""
        quartz = self._quartz()
        if quartz is None:
            raise RuntimeError(
                "Quartz is unavailable, so no key event could be "
                "posted.")
        create = getattr(quartz, "CGEventCreateKeyboardEvent", None)
        if create is None:
            raise RuntimeError(
                "CGEventCreateKeyboardEvent is unavailable in Quartz, "
                "so no key event could be posted.")
        event = create(None, int(keycode), bool(down))
        set_flags = getattr(quartz, "CGEventSetFlags", None)
        if set_flags is not None:
            set_flags(event, int(flags))
        self._post_event(event)
        return event

    def _unicode_key_event(self, char, down, flags=0):
        """Create + post one keyboard event carrying ``char`` via
        ``CGEventKeyboardSetUnicodeString`` (down or up). The
        keycode is 0, a placeholder — the character travels in
        the Unicode string, not the keycode. Raises
        ``RuntimeError`` when the API is missing."""
        quartz = self._quartz()
        if quartz is None:
            raise RuntimeError(
                "Quartz is unavailable, so no key event could be "
                "posted.")
        create = getattr(quartz, "CGEventCreateKeyboardEvent", None)
        if create is None:
            raise RuntimeError(
                "CGEventCreateKeyboardEvent is unavailable in Quartz, "
                "so no key event could be posted.")
        set_unicode = getattr(
            quartz, "CGEventKeyboardSetUnicodeString", None)
        if set_unicode is None:
            raise RuntimeError(
                "CGEventKeyboardSetUnicodeString is unavailable in "
                "Quartz, so no Unicode key event could be posted.")
        event = create(None, 0, bool(down))
        set_unicode(event, len(char), char)
        set_flags = getattr(quartz, "CGEventSetFlags", None)
        if set_flags is not None:
            set_flags(event, int(flags))
        self._post_event(event)
        return event

    def _pixels_to_quartz_point(self, x, y):
        """True pixels → Quartz ``(x, y)`` points (flip-Y +
        scale, the 3a helpers in reverse), or None when the
        display geometry cannot be read."""
        try:
            main = self._main_bounds_points()
            if main is None:
                return None
            scale = self._main_scale() or 1.0
            return pixels_point_to_quartz(int(x), int(y), main[3],
                                          scale)
        except Exception:  # noqa: BLE001 — unreadable geometry
            return None

    def _current_cursor_pixels(self):
        """The cursor position in true pixels, or None when it
        cannot be read. ``CGEventCreate`` +
        ``CGEventGetLocation`` (Quartz points) → pixels via the
        3a helpers. Never raises."""
        try:
            quartz = self._quartz()
            if quartz is None:
                return None
            create = getattr(quartz, "CGEventCreate", None)
            get_location = getattr(quartz, "CGEventGetLocation", None)
            if create is None or get_location is None:
                return None
            point = get_location(create(None))
            if point is None:
                return None
            try:
                qx, qy = float(point[0]), float(point[1])
            except (TypeError, IndexError, KeyError):
                qx, qy = float(point.x), float(point.y)
            main = self._main_bounds_points()
            if main is None:
                return None
            scale = self._main_scale() or 1.0
            return (int(round(qx * scale)),
                    int(round((main[3] - qy) * scale)))
        except Exception:  # noqa: BLE001 — unreadable position
            return None

    def _mouse_event(self, event_type, x, y, button):
        """Create + post one mouse event at the true-pixel point
        (converted to Quartz points). Raises ``RuntimeError``
        when the geometry or the API is missing."""
        point = self._pixels_to_quartz_point(x, y)
        if point is None:
            raise RuntimeError(
                "the display geometry could not be read, so no mouse "
                "event could be posted.")
        quartz = self._quartz()
        if quartz is None:
            raise RuntimeError(
                "Quartz is unavailable, so no mouse event could be "
                "posted.")
        create = getattr(quartz, "CGEventCreateMouseEvent", None)
        if create is None:
            raise RuntimeError(
                "CGEventCreateMouseEvent is unavailable in Quartz, so "
                "no mouse event could be posted.")
        event = create(None, int(event_type), point, int(button))
        self._post_event(event)
        return event

    @staticmethod
    def _takeover_moved(current, expected, tolerance=2):
        """True when the cursor is somewhere the glide did not
        put it (beyond ``tolerance`` px) — or when the position
        cannot be read at all, which the guard treats as moved
        rather than verifying blind."""
        if current is None or expected is None:
            return True
        return (abs(current[0] - expected[0]) > tolerance
                or abs(current[1] - expected[1]) > tolerance)

    def _glide_to(self, tx, ty, event_type, button):
        """Stepped glide to ``(tx, ty)`` true pixels, posting
        ``event_type`` per step (moved, or a dragged type while a
        button is held). Returns ``("ok", (tx, ty))`` on arrival,
        ``("takeover", current)`` when the cursor moved somewhere
        this glide did not put it, ``("unreadable", None)`` when
        the cursor position could not be read mid-glide. When the
        position cannot be read at all at the start, a single
        event is posted (no guard is possible then) and
        ``("ok", (tx, ty))`` is returned. Never raises."""
        try:
            tx, ty = int(tx), int(ty)
        except (TypeError, ValueError):
            return "unreadable", None
        start = self._current_cursor_pixels()
        if start is None:
            try:
                self._mouse_event(event_type, tx, ty, button)
            except Exception:  # noqa: BLE001 — unreadable position
                return "unreadable", None
            return "ok", (tx, ty)
        if start == (tx, ty):
            return "ok", (tx, ty)
        steps = max(1, int(self._INPUT_GLIDE_STEPS))
        sleep = float(self._INPUT_GLIDE_STEP_SLEEP)
        expected = start
        for i in range(1, steps + 1):
            current = self._current_cursor_pixels()
            if current is None:
                return "unreadable", None
            if self._takeover_moved(
                    current, expected,
                    self._INPUT_TAKEOVER_TOLERANCE_PX):
                return "takeover", current
            px = int(round(start[0] + (tx - start[0]) * i / steps))
            py = int(round(start[1] + (ty - start[1]) * i / steps))
            try:
                self._mouse_event(event_type, px, py, button)
            except Exception:  # noqa: BLE001 — a failed step aborts
                return "unreadable", None
            expected = (px, py)
            if i < steps and sleep > 0:
                time.sleep(sleep)
        return "ok", (tx, ty)

    def _mouse_button(self, button):
        """``(down_type, up_type, dragged_type, cg_button)`` for
        "left" / "right" / "middle", or None for an unknown
        button. Event types are read from Quartz when present,
        else the documented literals."""
        name = (button or "").strip().lower()
        mapping = {
            "left": (self._quartz_const(
                         "kCGEventLeftMouseDown",
                         self._CG_EVENT_LEFT_MOUSE_DOWN),
                     self._quartz_const(
                         "kCGEventLeftMouseUp",
                         self._CG_EVENT_LEFT_MOUSE_UP),
                     self._quartz_const(
                         "kCGEventLeftMouseDragged",
                         self._CG_EVENT_LEFT_MOUSE_DRAGGED),
                     self._CG_MOUSE_BUTTON_LEFT),
            "right": (self._quartz_const(
                          "kCGEventRightMouseDown",
                          self._CG_EVENT_RIGHT_MOUSE_DOWN),
                      self._quartz_const(
                          "kCGEventRightMouseUp",
                          self._CG_EVENT_RIGHT_MOUSE_UP),
                      self._quartz_const(
                          "kCGEventRightMouseDragged",
                          self._CG_EVENT_RIGHT_MOUSE_DRAGGED),
                      self._CG_MOUSE_BUTTON_RIGHT),
            "middle": (self._quartz_const(
                           "kCGEventOtherMouseDown",
                           self._CG_EVENT_OTHER_MOUSE_DOWN),
                       self._quartz_const(
                           "kCGEventOtherMouseUp",
                           self._CG_EVENT_OTHER_MOUSE_UP),
                       self._quartz_const(
                           "kCGEventOtherMouseDragged",
                           self._CG_EVENT_OTHER_MOUSE_DRAGGED),
                       self._CG_MOUSE_BUTTON_CENTER),
        }
        return mapping.get(name)

    @staticmethod
    def _release_failure_note(failed):
        """Honest tail for a hotkey receipt whose key release(s)
        failed (mirrors the Windows ``_release_failure_note``
        shape): the stuck key is named, and the rescue is the
        user's own tap — there is no automatic rescue on this
        path."""
        names = ", ".join(failed)
        return (" — but the release of %s failed, so %s may still be "
                "physically down. Tap the key yourself to release it — "
                "there is no automatic rescue on this path."
                % (names, names))

    def _focused_password_verdict(self):
        """True / False / "unknown" for the currently focused
        element, via the a11y seam — the direct-call password
        gate (the mixin already gates its own calls, but a direct
        call must still never type into a password field). None
        when no focused element is known (no verdict — the
        caller proceeds, the mixin parity). Never raises."""
        try:
            _handled, focused = self.a11y_focused()
        except Exception:  # noqa: BLE001 — unreadable focus is unknown
            return None
        if not isinstance(focused, dict):
            return None
        verdict = focused.get("is_password")
        if verdict is True:
            return True
        if verdict is False:
            return False
        return "unknown"

    def _type_text_impl(self, text):
        """``(ok, receipt)`` for typing ``text``: the trust gate,
        the direct-call password gate, then one Unicode down/up
        pair per character. The typed text never appears in the
        receipt — only the character count (and the destination
        window name where known). A mid-text failure reports how
        many characters were typed before it."""
        if text is None:
            return False, "Nothing to type: no text was given."
        text = str(text)
        if not text:
            return False, "Nothing to type: text was empty."
        undeliverable = self._input_undeliverable()
        if undeliverable is not None:
            return False, undeliverable
        verdict = self._focused_password_verdict()
        if verdict is True:
            return False, ("That's a password field — passwords are "
                           "yours to type, I won't.")
        if verdict == "unknown":
            return False, ("I can't verify the focused field isn't a "
                           "password field, so I won't type into it.")
        typed = 0
        try:
            for char in text:
                self._unicode_key_event(char, True)
                self._unicode_key_event(char, False)
                typed += 1
        except Exception as exc:  # noqa: BLE001 — a failed key refuses
            return False, (f"Could not type text "
                           f"({type(exc).__name__}: {exc}) — {typed} of "
                           f"{len(text)} character(s) were typed before "
                           "the failure, and nothing further was typed.")
        result = f"Typed {len(text)} character(s) into the focused app."
        try:
            fg = self.foreground()
        except Exception:  # noqa: BLE001 — an unreadable title is omitted
            fg = None
        if isinstance(fg, dict):
            title = fg.get("title")
            if title:
                result += f" It went to: {title}."
        return True, result

    def input_type_text(self, text):
        """The receipt string for typing ``text`` (see
        ``_type_text_impl``)."""
        _ok, receipt = self._type_text_impl(text)
        return receipt

    def _resolve_key_parts(self, keys, verb="pressed"):
        """Parse a ``+``-combo into ``(combo, modifiers, key,
        keycode, error)`` — the resolution ``_press_hotkey_impl``
        and the M3 hold/release pair share, so one spelling
        never resolves differently in the two paths. ``modifiers``
        is the ordered modifier names, ``key`` the single
        non-modifier part (or None for a modifiers-only hold),
        ``keycode`` its CG keycode (or None for a single
        character with no US keycode, which travels via the
        Unicode-string event). ``error`` is the refusal string
        when the combo cannot be pressed/held, else None —
        ``verb`` phrases it ("pressed" for a press, "held" for
        a hold). The trust gate is NOT checked here: the caller
        checks it after resolution, so an unknown key gets its
        own refusal instead of the generic undeliverable one."""
        parts = [p.strip().lower()
                 for p in str(keys or "").split("+") if p.strip()]
        if not parts:
            return None, [], None, None, (
                "No keys given. Example: 'ctrl+c', "
                "'alt+tab' or 'enter'.")
        combo = "+".join(parts)
        modifiers = []
        key = None
        for part in parts:
            if part in self._INPUT_MODIFIERS:
                modifiers.append(part)
            elif key is None:
                key = part
            else:
                return combo, modifiers, key, None, (
                    f"Hotkey '{combo}' has more than one "
                    "non-modifier key — only one key plus "
                    f"modifiers can be {verb}, so nothing was "
                    f"{verb}.")
        # The unknown-key refusal is NOT raised here: the caller
        # checks it AFTER the trust gate (the original press
        # order — an untrusted system gets the undeliverable
        # sentence, not the unknown-key one). See
        # _unknown_key_error.
        keycode = self._KEYCODE_MAP.get(key) \
            if key is not None else None
        return combo, modifiers, key, keycode, None

    @staticmethod
    def _unknown_key_error(key, verb="pressed"):
        """The unknown-key refusal for a resolved ``key`` (a
        multi-character name with no CG keycode), or None when
        the key is known / a single character (Unicode path).
        Called AFTER the trust gate, preserving the press order."""
        if key is not None and key not in MacNative._KEYCODE_MAP \
                and len(key) != 1:
            return (f"Unknown key: '{key}' — nothing was "
                    f"{verb}. Known keys include return, enter, "
                    "tab, space, escape, backspace, delete, the "
                    "arrow keys, home, end, pageup, pagedown, "
                    "f1–f12, and single characters.")
        return None

    def _press_hotkey_impl(self, keys):
        """``(ok, receipt)`` for pressing a ``+``-combo. Unknown
        key names are refused BY NAME (handled, so the call never
        falls through to the unavailable sentence). Modifiers go
        down first, the key goes down/up, modifiers come up in
        reverse — the ups in a ``finally``, even when the key
        press itself raises. A keycode is used where one is known
        (a combo needs a real keycode); a single character with
        no US keycode goes through the Unicode-string event."""
        combo, modifiers, key, keycode, error = \
            self._resolve_key_parts(keys, verb="pressed")
        if error is not None:
            return False, error
        undeliverable = self._input_undeliverable()
        if undeliverable is not None:
            return False, undeliverable
        error = self._unknown_key_error(key, verb="pressed")
        if error is not None:
            return False, error
        pressed = []  # (name, flag, keycode) modifiers currently down
        flags = 0
        press_error = None
        release_failed = []
        try:
            for name in modifiers:
                _label, flag, code = self._INPUT_MODIFIERS[name]
                flags |= flag
                self._key_event(code, True, flags)
                pressed.append((name, flag, code))
            if key is not None:
                if keycode is not None:
                    self._key_event(keycode, True, flags)
                    self._key_event(keycode, False, flags)
                else:
                    self._unicode_key_event(key, True, flags)
                    self._unicode_key_event(key, False, flags)
        except Exception as exc:  # noqa: BLE001 — a failed press refuses
            press_error = exc
        finally:
            for name, flag, code in reversed(pressed):
                flags &= ~flag
                try:
                    self._key_event(code, False, flags)
                except Exception:  # noqa: BLE001 — a stuck key is named
                    release_failed.append(name)
        if press_error is not None:
            message = (f"Could not press hotkey '{combo}' "
                       f"({type(press_error).__name__}: "
                       f"{press_error})")
            if release_failed:
                message += self._release_failure_note(release_failed)
            return False, message
        if release_failed:
            return True, ("Pressed hotkey: %s%s"
                          % (combo,
                             self._release_failure_note(release_failed)))
        return True, f"Pressed hotkey: {combo}"

    def input_press_hotkey(self, keys):
        """The receipt string for pressing ``keys`` (see
        ``_press_hotkey_impl``)."""
        _ok, receipt = self._press_hotkey_impl(keys)
        return receipt

    # -- key hold / release (M3, Mac catch-up) ----------------------
    #
    # The down-only / up-only halves of a hotkey, through the same
    # CGEventPost engine press_hotkey uses (same keycode table,
    # same trust gate, same flags discipline). Games and pro apps
    # need them: hold W to walk, hold Shift while dragging.
    # The caller (core/desktop/control_input.py) owns the
    # duration, the cross-call watchdog cap and the failsafe-trip
    # slice — this provider only posts the events and records
    # what is down, so a release posts the matching key-up.
    # One honest limit, stated here and in the M3 record: a
    # failsafe trip does NOT release a cross-call Mac hold (the
    # failsafe's release path is SendInput-keyed); the watchdog
    # cap in the caller is the rescue for a hold nobody releases.
    # A release of a key VYUK did not record as held still posts
    # a key-up (a no-op when the key is already up) and says so
    # — the call is a rescue, not a claim, mirroring Windows.

    def _hold_key_event(self, kind, code, down, flags):
        """Post one held-key event: "keycode" posts the CG
        keycode, "unicode" the single character."""
        if kind == "unicode":
            self._unicode_key_event(code, down, flags)
        else:
            self._key_event(code, down, flags)

    def _hold_parts(self, combo, modifiers, key, keycode):
        """The down-order event list for a resolved combo:
        ``[(name, kind, code, flags)]`` — modifiers first (flags
        accumulating), then the key with the full flags. A
        modifiers-only combo holds just the modifiers."""
        parts = []
        flags = 0
        for name in modifiers:
            _label, flag, code = self._INPUT_MODIFIERS[name]
            flags |= flag
            parts.append((name, "keycode", code, flags))
        if key is not None:
            if keycode is not None:
                parts.append((key, "keycode", keycode, flags))
            else:
                parts.append((key, "unicode", key, flags))
        return parts

    def input_hold_key(self, keys):
        """The receipt string for holding ``keys`` down (down
        events only — the matching ups come from
        ``input_release_key``). ``"Holding {combo}."`` on
        success; the refusal names the reason (unknown key, the
        trust gate, a failed post) and nothing is left down
        after a failed hold — keys that already went down are
        released here before returning."""
        combo, modifiers, key, keycode, error = \
            self._resolve_key_parts(keys, verb="held")
        if error is not None:
            return error
        undeliverable = self._input_undeliverable()
        if undeliverable is not None:
            return undeliverable
        error = self._unknown_key_error(key, verb="held")
        if error is not None:
            return error
        parts = self._hold_parts(combo, modifiers, key, keycode)
        sent = []
        try:
            for name, kind, code, flags in parts:
                self._hold_key_event(kind, code, True, flags)
                sent.append((name, kind, code, flags))
        except Exception as exc:  # noqa: BLE001 — a failed hold
            # releases what already went down, never a partial combo.
            for name, kind, code, flags in reversed(sent):
                try:
                    self._hold_key_event(kind, code, False, flags)
                except Exception:  # noqa: BLE001 — release best-effort
                    pass
            return (f"Could not hold '{combo}' "
                    f"({type(exc).__name__}: {exc}) — nothing is "
                    "being held.")
        for name, kind, code, flags in sent:
            self._held_keys[name] = {"kind": kind, "code": code,
                                     "flags": flags}
        return f"Holding {combo}."

    def input_release_key(self, keys):
        """The receipt string for releasing ``keys`` VYUK is
        holding — the end of a cross-call hold, or the rescue
        for a key whose release failed. ``"Released {combo}."``
        when every part was recorded as held; a key VYUK did
        not record still gets a key-up (a no-op when already
        up) and the receipt says so. A failed key-up names the
        stuck key; the entry stays recorded so a later release
        can retry it."""
        combo, modifiers, key, keycode, error = \
            self._resolve_key_parts(keys, verb="held")
        if error is not None:
            return error
        undeliverable = self._input_undeliverable()
        if undeliverable is not None:
            return undeliverable
        error = self._unknown_key_error(key, verb="held")
        if error is not None:
            return error
        parts = self._hold_parts(combo, modifiers, key, keycode)
        was_held = []
        failed = []
        for name, kind, code, flags in reversed(parts):
            recorded = self._held_keys.get(name)
            if recorded is not None:
                was_held.append(name)
            try:
                self._hold_key_event(kind, code, False, flags)
            except Exception:  # noqa: BLE001 — a stuck key is named
                failed.append(name)
                continue
            self._held_keys.pop(name, None)
        if failed:
            names = ", ".join(failed)
            return (f"Could not release {combo}: the key-up was not "
                    f"accepted for {names} — {names} may still be "
                    "physically down. Tap the key yourself to release "
                    "it — there is no automatic rescue on this path.")
        if was_held:
            return f"Released {combo} (was held by VYUK)."
        return (f"Released {combo}. It was not recorded as held by "
                "VYUK — a key-up was sent anyway as a rescue, which "
                "is a no-op when the key is already up.")

    def mouse_button_state(self, button="left"):
        """True / False for a mouse button's current HID state,
        or None when it cannot be read. ``CGEventSourceButtonState``
        — a HID-state read, not an event tap: no Input Monitoring
        grant is needed to ask whether the button is down right
        now. The teach observer polls this to see the user's
        clicks (keystrokes, which need a tap, are out of scope).
        Never raises."""
        name = (button or "left").strip().lower()
        mapping = {"left": self._CG_MOUSE_BUTTON_LEFT,
                   "right": self._CG_MOUSE_BUTTON_RIGHT,
                   "middle": self._CG_MOUSE_BUTTON_CENTER}
        code = mapping.get(name)
        if code is None:
            return None
        try:
            quartz = self._quartz()
            if quartz is None:
                return None
            fn = getattr(quartz, "CGEventSourceButtonState", None)
            if fn is None:
                return None
            state = self._quartz_const(
                "kCGEventSourceStateHIDSystemState", 1)
            return bool(fn(state, int(code)))
        except Exception:  # noqa: BLE001 — unreadable state is unknown
            return None

    def input_move(self, tx, ty):
        """The receipt string for gliding the cursor to ``(tx,
        ty)`` true pixels (the 0.6s Windows duration shape, as a
        fixed step count — the mixin passes no duration)."""
        undeliverable = self._input_undeliverable()
        if undeliverable is not None:
            return undeliverable
        try:
            tx, ty = int(tx), int(ty)
        except (TypeError, ValueError):
            return "Cursor move needs a target: x/y as numbers."
        moved_type = self._quartz_const(
            "kCGEventMouseMoved", self._CG_EVENT_MOUSE_MOVED)
        status, point = self._glide_to(
            tx, ty, moved_type, self._CG_MOUSE_BUTTON_LEFT)
        if status == "ok":
            return f"Moved cursor to ({tx}, {ty})."
        if status == "takeover":
            return (f"Mouse move stopped at ({point[0]}, {point[1]}) "
                    "— the mouse moved somewhere else mid-glide, so "
                    "the move was aborted rather than fighting for "
                    "control.")
        return ("Mouse move stopped — the cursor position could not "
                "be read mid-glide, so the move was aborted rather "
                "than moving blind.")

    def _do_click(self, button, count, tx, ty):
        """``(ok, sentence, stuck)``: glide-then-click mechanics
        shared by ``input_click`` and ``input_mouse``. ``sentence``
        is the abort/failure sentence when not ok, else None;
        ``stuck`` is True when a button release failed (the
        button may still be held down). The button down is always
        paired with an up in a ``finally``."""
        mapping = self._mouse_button(button)
        if mapping is None:
            return False, (f"Unknown mouse button: '{button}'. Use "
                           "left, right or middle — nothing was "
                           "clicked."), False
        down_type, up_type, _dragged, cg_button = mapping
        try:
            count = max(1, int(count))
        except (TypeError, ValueError):
            count = 1
        try:
            tx, ty = int(tx), int(ty)
        except (TypeError, ValueError):
            return False, "Cursor click needs a target: x/y as numbers.", False
        moved_type = self._quartz_const(
            "kCGEventMouseMoved", self._CG_EVENT_MOUSE_MOVED)
        status, point = self._glide_to(
            tx, ty, moved_type, self._CG_MOUSE_BUTTON_LEFT)
        if status != "ok":
            if status == "takeover":
                return False, (f"Click aborted: the mouse moved to "
                               f"({point[0]}, {point[1]}) mid-glide, so "
                               "nothing was clicked."), False
            return False, ("Click aborted: the cursor position could "
                           "not be read mid-glide, so nothing was "
                           "clicked."), False
        stuck = False
        try:
            for _ in range(count):
                try:
                    self._mouse_event(down_type, tx, ty, cg_button)
                finally:
                    try:
                        self._mouse_event(up_type, tx, ty, cg_button)
                    except Exception:  # noqa: BLE001 — a stuck button is named
                        stuck = True
        except Exception as exc:  # noqa: BLE001 — a failed click refuses
            return False, (f"Could not click at ({tx}, {ty}) "
                           f"({type(exc).__name__}: {exc}) — the click "
                           "may not have landed."), stuck
        return True, None, stuck

    def input_click(self, button, count, tx, ty):
        """The receipt string for a glide-then-click: the button,
        count and point are named (single, double, or N times)."""
        undeliverable = self._input_undeliverable()
        if undeliverable is not None:
            return undeliverable
        button_name = (button or "left").strip().lower()
        ok, sentence, stuck = self._do_click(button, count, tx, ty)
        if not ok:
            return sentence
        try:
            count = max(1, int(count))
        except (TypeError, ValueError):
            count = 1
        try:
            tx, ty = int(tx), int(ty)
        except (TypeError, ValueError):
            tx, ty = 0, 0
        if count == 1:
            receipt = (f"Clicked at ({tx}, {ty}) with the "
                       f"{button_name} button.")
        elif count == 2:
            receipt = (f"Double-clicked at ({tx}, {ty}) with the "
                       f"{button_name} button.")
        else:
            receipt = (f"Clicked {count} times at ({tx}, {ty}) with "
                       f"the {button_name} button.")
        if stuck:
            receipt += (" The button release failed, so the button may "
                        "still be held down — click once more to release "
                        "it.")
        return receipt

    def input_scroll(self, amount, x, y, horizontal=False):
        """The receipt string for a scroll-wheel event at
        ``(x, y)``. The wheel event posts at the OS cursor
        location, which the mixin tracks as ``(x, y)`` — the
        receipt names the requested point, matching the fake
        backend's shape. Vertical is one wheel (positive =
        up); horizontal is two wheels (positive = right)."""
        undeliverable = self._input_undeliverable()
        if undeliverable is not None:
            return undeliverable
        try:
            amt = int(amount)
        except (TypeError, ValueError):
            return "Scroll amount must be a number (-20..20)."
        amt = max(-20, min(20, amt))
        if amt == 0:
            return "Scroll amount is 0 — nothing scrolled."
        if x is None or y is None:
            current = self._current_cursor_pixels()
            if current is None:
                return ("Could not read the cursor position, so nothing "
                        "was scrolled.")
            x, y = current
        else:
            try:
                x, y = int(x), int(y)
            except (TypeError, ValueError):
                return "Scroll needs x/y as numbers."
        horizontal = bool(horizontal)
        try:
            quartz = self._quartz()
            if quartz is None:
                raise RuntimeError(
                    "Quartz is unavailable, so no scroll event could "
                    "be posted.")
            create = getattr(quartz, "CGEventCreateScrollWheelEvent",
                             None)
            if create is None:
                raise RuntimeError(
                    "CGEventCreateScrollWheelEvent is unavailable in "
                    "Quartz, so no scroll event could be posted.")
            units = self._quartz_const("kCGScrollEventUnitLine",
                                       self._CG_SCROLL_UNIT_LINE)
            if horizontal:
                event = create(None, units, 2, 0, amt)
                direction = "right" if amt > 0 else "left"
            else:
                event = create(None, units, 1, amt)
                direction = "up" if amt > 0 else "down"
            self._post_event(event)
        except Exception as exc:  # noqa: BLE001 — a failed scroll refuses
            return (f"Could not scroll ({type(exc).__name__}: {exc}) — "
                    "nothing was scrolled.")
        return f"Scrolled {direction} by {abs(amt)} at ({x}, {y})."

    def input_drag(self, sx, sy, tx, ty):
        """The receipt string for a drag: glide to the start
        (button up), button down, stepped dragged moves, button
        up in a ``finally`` — including on takeover abort, when
        the receipt says where the drag stopped and that the
        button was released."""
        undeliverable = self._input_undeliverable()
        if undeliverable is not None:
            return undeliverable
        try:
            sx, sy, tx, ty = (int(sx), int(sy), int(tx), int(ty))
        except (TypeError, ValueError):
            return "Drag needs start and end x/y as numbers."
        down_type = self._quartz_const(
            "kCGEventLeftMouseDown", self._CG_EVENT_LEFT_MOUSE_DOWN)
        up_type = self._quartz_const(
            "kCGEventLeftMouseUp", self._CG_EVENT_LEFT_MOUSE_UP)
        dragged_type = self._quartz_const(
            "kCGEventLeftMouseDragged",
            self._CG_EVENT_LEFT_MOUSE_DRAGGED)
        moved_type = self._quartz_const(
            "kCGEventMouseMoved", self._CG_EVENT_MOUSE_MOVED)
        left = self._CG_MOUSE_BUTTON_LEFT
        status, point = self._glide_to(sx, sy, moved_type, left)
        if status != "ok":
            if status == "takeover":
                return (f"Drag aborted before it started: the mouse "
                        f"moved to ({point[0]}, {point[1]}) mid-glide, "
                        "so nothing was dragged.")
            return ("Drag aborted before it started: the cursor "
                    "position could not be read mid-glide, so nothing "
                    "was dragged.")
        try:
            self._mouse_event(down_type, sx, sy, left)
        except Exception as exc:  # noqa: BLE001 — a failed press refuses
            return (f"Could not start the drag at ({sx}, {sy}) "
                    f"({type(exc).__name__}: {exc}) — nothing was "
                    "dragged.")
        end = (tx, ty)
        aborted = None  # "takeover" | "unreadable" | None
        stuck = False
        try:
            status, point = self._glide_to(tx, ty, dragged_type, left)
            if status == "ok":
                end = (tx, ty)
            elif status == "takeover":
                end = point
                aborted = "takeover"
            else:
                end = self._current_cursor_pixels() or (sx, sy)
                aborted = "unreadable"
        finally:
            try:
                self._mouse_event(up_type, end[0], end[1], left)
            except Exception:  # noqa: BLE001 — a stuck button is named
                stuck = True
        if aborted == "takeover":
            return (f"Drag stopped at ({end[0]}, {end[1]}) — the mouse "
                    "moved somewhere else mid-drag, so the drag was "
                    "aborted and the button released.")
        if aborted == "unreadable":
            return ("Drag stopped — the cursor position could not be "
                    "read mid-drag, so the drag was aborted and the "
                    "button released.")
        receipt = f"Dragged from ({sx}, {sy}) to ({tx}, {ty})."
        if stuck:
            receipt += (" The button release failed, so the button may "
                        "still be held down — click once to release it.")
        return receipt

    def input_mouse(self, action, x=None, y=None, amount=3):
        """The receipt string for the legacy ``mouse_control``
        hand: move / click / double_click / right_click / scroll
        (the mixin calls this as ``_os_input("mouse", ...)``).
        The click receipts name the action and point, matching
        the fake backend's shape."""
        undeliverable = self._input_undeliverable()
        if undeliverable is not None:
            return undeliverable
        action = (action or "").strip().lower()
        valid = ("move", "click", "double_click", "right_click",
                 "scroll")
        if action not in valid:
            return (f"Unknown mouse action: '{action}'. Use one of: "
                    f"{', '.join(valid)}.")
        if action == "move":
            if x is None or y is None:
                return "Mouse 'move' needs both x and y coordinates."
            try:
                x, y = int(x), int(y)
            except (TypeError, ValueError):
                return "Mouse 'move' needs both x and y coordinates."
            moved_type = self._quartz_const(
                "kCGEventMouseMoved", self._CG_EVENT_MOUSE_MOVED)
            status, point = self._glide_to(
                x, y, moved_type, self._CG_MOUSE_BUTTON_LEFT)
            if status == "ok":
                return f"Moved mouse to ({x}, {y})."
            if status == "takeover":
                return (f"Mouse move stopped at ({point[0]}, "
                        f"{point[1]}) — the mouse moved somewhere else "
                        "mid-glide, so the move was aborted rather than "
                        "fighting for control.")
            return ("Mouse move stopped — the cursor position could not "
                    "be read mid-glide, so the move was aborted rather "
                    "than moving blind.")
        if action == "scroll":
            return self.input_scroll(amount, x, y, horizontal=False)
        mapping = {"click": ("left", 1),
                   "double_click": ("left", 2),
                   "right_click": ("right", 1)}
        button, count = mapping[action]
        if x is None or y is None:
            current = self._current_cursor_pixels()
            if current is None:
                return ("Could not read the cursor position, so nothing "
                        "was clicked.")
            x, y = current
        try:
            x, y = int(x), int(y)
        except (TypeError, ValueError):
            return ("Mouse click needs both x and y coordinates as "
                    "numbers.")
        ok, sentence, stuck = self._do_click(button, count, x, y)
        if not ok:
            return sentence
        receipt = f"Clicked ({action}) at ({x}, {y})."
        if stuck:
            receipt += (" The button release failed, so the button may "
                        "still be held down — click once more to release "
                        "it.")
        return receipt

    def input_cursor_position(self):
        """``(handled, (x, y) | None)``: the cursor position in
        true pixels. A read — no trust gate (like 3b's
        list/foreground reads). ``(False, None)`` when the
        position cannot be read, so the mixin phrases its honest
        unreadable sentence."""
        pos = self._current_cursor_pixels()
        if pos is None:
            return False, None
        return True, pos

    def input(self, method, *args, **kw):
        """The ``_os_input`` seam: ``(handled, result)``.

        ``type_text`` → the receipt string; ``press_hotkey`` →
        the receipt string; ``hold_key`` / ``release_key`` → the
        receipt string (M3: down-only / up-only halves of a
        hotkey); ``mouse_button_state`` → True/False/None (M3:
        the left/right button's state right now, for the teach
        observer's click edge); ``mouse`` → the receipt string;
        ``move`` / ``click`` / ``scroll`` / ``drag`` → the
        receipt string; ``cursor_position`` → ``(x, y)`` true
        pixels or ``(False, None)``. Unknown methods are
        unhandled (``(False, None)``) so the caller falls through
        to the honest unavailable sentence; frameworks absent, or
        a Quartz without the CGEvent input API, → ``(False, None)``
        for the same reason. Accessibility untrusted (or the trust
        probe unavailable) → ``(True, undeliverable sentence)``
        from the gated methods — the input is refused, never
        silently dropped. Never raises."""
        method = (method or "").strip()
        if method not in ("type_text", "press_hotkey", "hold_key",
                          "release_key", "mouse_button_state", "mouse",
                          "move", "click", "scroll", "drag",
                          "cursor_position"):
            return False, None
        available, _reason = self.frameworks_available()
        if not available:
            return False, None
        if not self._input_api_available():
            # No CGEvent input API in this Quartz: there is no
            # input engine to run, so the call falls through to
            # the honest unavailable sentence — it is not a failed
            # delivery.
            return False, None
        try:
            if method == "type_text":
                text = args[0] if args else kw.get("text", "")
                return True, self.input_type_text(text)
            if method == "press_hotkey":
                keys = args[0] if args else kw.get("keys", "")
                return True, self.input_press_hotkey(keys)
            if method == "hold_key":
                keys = args[0] if args else kw.get("keys", "")
                return True, self.input_hold_key(keys)
            if method == "release_key":
                keys = args[0] if args else kw.get("keys", "")
                return True, self.input_release_key(keys)
            if method == "mouse_button_state":
                button = args[0] if args else kw.get("button", "left")
                return True, self.mouse_button_state(button)
            if method == "mouse":
                action = args[0] if args else kw.get("action", "")
                x = kw.get("x", args[1] if len(args) > 1 else None)
                y = kw.get("y", args[2] if len(args) > 2 else None)
                amount = kw.get(
                    "amount", args[3] if len(args) > 3 else 3)
                return True, self.input_mouse(action, x=x, y=y,
                                              amount=amount)
            if method == "move":
                tx = args[0] if args else kw.get("x")
                ty = args[1] if len(args) > 1 else kw.get("y")
                return True, self.input_move(tx, ty)
            if method == "click":
                button = args[0] if args else kw.get("button", "left")
                count = args[1] if len(args) > 1 else kw.get("count", 1)
                tx = args[2] if len(args) > 2 else kw.get("x")
                ty = args[3] if len(args) > 3 else kw.get("y")
                return True, self.input_click(button, count, tx, ty)
            if method == "scroll":
                amt = args[0] if args else kw.get("amount")
                x = args[1] if len(args) > 1 else kw.get("x")
                y = args[2] if len(args) > 2 else kw.get("y")
                horizontal = args[3] if len(args) > 3 else kw.get(
                    "horizontal", False)
                return True, self.input_scroll(amt, x, y, horizontal)
            if method == "drag":
                sx = args[0] if args else kw.get("x1")
                sy = args[1] if len(args) > 1 else kw.get("y1")
                tx = args[2] if len(args) > 2 else kw.get("x2")
                ty = args[3] if len(args) > 3 else kw.get("y2")
                return True, self.input_drag(sx, sy, tx, ty)
            if method == "cursor_position":
                return self.input_cursor_position()
        except Exception:  # noqa: BLE001 — an input failure refuses
            return False, None
        return False, None

    # -- the grab ----------------------------------------------------

    def _make_cgrect(self, quartz, x, y, w, h):
        """A Quartz rect for ``CGWindowListCreateImage`` from
        ``(x, y, w, h)`` points — ``CGRectMake`` when the binding
        has it, else the flat tuple (which pyobjc also accepts for
        struct arguments in the fakes' shape)."""
        maker = getattr(quartz, "CGRectMake", None)
        if callable(maker):
            return maker(x, y, w, h)
        return (x, y, w, h)

    def grab(self, full_screen: bool = False, rect=None):
        """The screenshot seam: ``grab(full_screen, rect) -> PIL
        Image``. ``rect`` is an optional top-left-pixel crop
        ``(left, top, right, bottom)`` (the mixin passes
        ``foreground_window_rect()`` on the seam path); without
        one, a non-full-screen grab resolves the frontmost window
        itself. Returns None when the native frameworks are
        unavailable. Raises :class:`ScreenRecordingDeniedError`
        when the grant is denied and ``RuntimeError`` when denial
        cannot be probed or the image cannot be read — never a
        wallpaper frame, never a partial frame."""
        frameworks, _reason = self._load_frameworks()
        if frameworks is None:
            return None
        quartz = getattr(frameworks, "Quartz", None)
        if quartz is None:
            return None
        self._check_screen_recording(quartz)
        appkit = getattr(frameworks, "AppKit", None)

        main = self._main_bounds_points()
        if main is None:
            raise RuntimeError(
                "Screen capture could not determine the display "
                "geometry, so no screenshot was taken.")
        main_h = main[3]
        scale = self._main_scale() or 1.0

        on_screen_only = quartz.kCGWindowListOptionOnScreenOnly
        null_id = quartz.kCGNullWindowID
        image_default = quartz.kCGWindowImageDefault
        infinite = getattr(quartz, "CGRectInfinite", None)

        # Resolve the capture: (cg_rect, list_option, window_id,
        # expected_pixel_size | None, cropped, crop_rect_px | None).
        crop_rect_px = None
        expected_px = None
        cropped = False
        if full_screen:
            cg_rect = infinite if infinite is not None else \
                self._make_cgrect(quartz, *self._display_union_points())
            option = on_screen_only
            window_id = null_id
        else:
            explicit = None
            if rect is not None:
                try:
                    left, top, right, bottom = (int(v) for v in rect)
                    if right > left and bottom > top:
                        explicit = (left, top, right, bottom)
                except (TypeError, ValueError):
                    explicit = None
            if explicit is not None:
                qrect = pixels_rect_to_quartz(explicit, main_h, scale)
                if qrect is None:
                    raise RuntimeError(
                        "Screen capture could not convert the crop "
                        "rectangle to display coordinates, so no "
                        "screenshot was taken.")
                cg_rect = self._make_cgrect(quartz, *qrect)
                option = on_screen_only
                window_id = null_id
                expected_px = (explicit[2] - explicit[0],
                               explicit[3] - explicit[1])
                crop_rect_px = explicit
                cropped = True
            else:
                info = self._frontmost_window_info(quartz)
                if info is None:
                    # No foreground rect can be determined: grab
                    # full-screen and report cropped=False — never
                    # a full grab relabelled as a crop.
                    cg_rect = infinite if infinite is not None else \
                        self._make_cgrect(
                            quartz, *self._display_union_points())
                    option = on_screen_only
                    window_id = null_id
                else:
                    bounds_points, wid = info
                    cg_rect = self._make_cgrect(quartz, *bounds_points)
                    including = getattr(
                        quartz, "kCGWindowListOptionIncludingWindow",
                        None)
                    option = on_screen_only if including is None \
                        else on_screen_only | including
                    window_id = null_id if wid is None else wid
                    crop_rect_px = ax_window_bounds_to_pixels(
                        bounds_points, main_h, scale)
                    if crop_rect_px is not None:
                        expected_px = (
                            crop_rect_px[2] - crop_rect_px[0],
                            crop_rect_px[3] - crop_rect_px[1])
                        cropped = True

        try:
            cgimage = quartz.CGWindowListCreateImage(
                cg_rect, option, window_id, image_default)
        except Exception as exc:  # noqa: BLE001 — a failed grab is a refusal
            raise RuntimeError(
                "Screen capture failed "
                f"({type(exc).__name__}: {exc}), so no screenshot "
                "was taken.") from exc
        if cgimage is None:
            raise RuntimeError(
                "Screen capture returned no image, so no screenshot "
                "was taken.")
        try:
            image = _cgimage_to_pil(cgimage, quartz)
        except Exception as primary_exc:  # noqa: BLE001 — refuse honestly
            # The data-provider path refuses with an honest
            # RuntimeError already; a raw binding failure is
            # converted to one. The AppKit TIFF round-trip gets
            # one chance either way, and its own failure is
            # honest too.
            if appkit is None:
                if isinstance(primary_exc, RuntimeError):
                    raise
                raise RuntimeError(
                    "Screen capture produced an image VYUK could "
                    "not read, so no screenshot was taken."
                    ) from primary_exc
            image = _cgimage_to_pil_via_appkit(cgimage, appkit)
        # PIL crop guard (PORTING.md Area 4): if the grab ignored
        # the crop bbox, crop the image — the geometry record must
        # never lie. A smaller-than-asked image is kept as-is (no
        # pixels are invented); the meta reports its actual size.
        if expected_px is not None and tuple(image.size) != expected_px:
            if image.width >= expected_px[0] \
                    and image.height >= expected_px[1]:
                image = image.crop((0, 0, expected_px[0],
                                    expected_px[1]))
        self._last_grab_info = {
            "full_screen": bool(full_screen),
            "cropped": bool(cropped),
            "crop_left": crop_rect_px[0] if crop_rect_px else 0,
            "crop_top": crop_rect_px[1] if crop_rect_px else 0,
            "crop_width": (crop_rect_px[2] - crop_rect_px[0]
                           if crop_rect_px else 0),
            "crop_height": (crop_rect_px[3] - crop_rect_px[1]
                            if crop_rect_px else 0),
            "image_width": int(image.width),
            "image_height": int(image.height),
        }
        return image

    def _display_union_points(self):
        """The virtual desktop's union bounds ``(x, y, w, h)`` in
        Quartz points — the full-screen rect when ``CGRectInfinite``
        is unavailable. Main display only when nothing else can be
        read."""
        bounds = self._display_bounds_points()
        union = display_bounds_union(bounds) if bounds else None
        if union is None:
            main = self._main_bounds_points()
            if main is None:
                return (0.0, 0.0, 0.0, 0.0)
            return main
        min_x, min_y, max_x, max_y = union
        return (min_x, min_y, max_x - min_x, max_y - min_y)

    def last_grab_info(self):
        """A copy of the last grab's geometry record (``cropped``,
        crop origin/size, image size), or None before any grab."""
        if self._last_grab_info is None:
            return None
        return dict(self._last_grab_info)
