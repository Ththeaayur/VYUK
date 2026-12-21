"""B-D5 (2026-11-09) screen capture — the ONE dict-returning
wrapper a driver calls for screen frames, over DXcam (Desktop
Duplication, 240 Hz+).

GAPS-19 (2026-11-13, review flaws D-7 + D-8, §6.6): this module is
now the ONE capture owner — every frame in the product comes
through it. The vision path (capture_native_image), the skills
capture tools, the hands scroll/diff seam, the social-send guard
read-back and the display-size probes all delegate here (see
OWNER below). B-D5's "does NOT rewire capture_native_image"
boundary is superseded by GAPS-19: the rewire IS this batch.

THE GAP IT CLOSED (B-D5, proved first, file/line evidence)
----------------------------------------------------------
DXcam existed in the tree ONLY as a probe — nothing ever grabbed
a frame through it:

* ``core/capture.py:42`` ``dxcam_available()`` is an import
  probe (Windows + find_spec). ``capture_bakeoff_status()``
  (:74) has no winner ("DXcam vs windows-capture winner TBD
  by live trials"), and ``occluded_window_capture()`` returns
  "engine-unavailable ... no WGC engine is wired on this
  host". The dxgi-fallback rung had NO engine behind it.
* The only real capture was PIL ``ImageGrab.grab`` via
  ``core/desktop/vision_capture.py:231`` ``_grab_image`` —
  a slow GDI grab, all-screens or bbox, with NO per-monitor
  selection (no monitor id anywhere), NO timestamp, NO
  freshness guarantee, NO region validation (a bbox outside
  the screen is whatever Pillow does), and
  ``capture_native_image`` (``core/desktop/vision_manager.py:144``)
  raises whatever the grab raises.
* DXcam's licence was already recorded as CLEAR-SEAT
  (``core/pilot_licences_senses.py:198``: dxcam 0.3.0, MIT,
  © 2022 Rain, sdist LICENSE + PKG-INFO License-Expression)
  but it was NOT declared in requirements.txt/lock or
  THIRD_PARTY_LICENSES.md, and it was installed in NEITHER
  interpreter (both report ModuleNotFoundError).

GAPS-19 closed the D-7 half (the engine is now driven: the
vision + skills paths call it) and the D-8 half (ImageGrab is
now one backend behind this owner, not eight direct call
sites). What it did NOT close: the bake-off winner is still
undecided — live Windows trials are still owed, and a trial
cannot declare a winner on Linux probe data. The occluded-
window class still has no WGC engine (capture.py).

OWNER (GAPS-19) — where every frame comes from
------------------------------------------------
Backend selection, per call, in order: an explicitly injected
backend (tests / the prover) > the real DXcam backend > the
ImageGrab fallback backend. ``engine_available()`` /
``engine_status()`` report the OWNER: available when ANY
backend can be built, naming which one ("dxcam" or
"imagegrab"); ``dxcam_available()`` reports the DXcam engine
specifically. Every frame dict carries "backend": the engine
that actually served it ("dxcam", "imagegrab", or "injected"
for a test backend).

``grab(monitor, region)`` is the monitor-relative entry (the
B-D5 contract, unchanged). ``grab_virtual(bbox)`` is the
virtual-screen entry every caller in the tree uses: bbox is
(left, top, right, bottom) in virtual-screen pixels, None is
the whole virtual desktop. A bbox inside ONE monitor is
grabbed from that monitor through the selected backend (the
DXcam fast path when DXcam serves); a bbox spanning monitors
is grabbed through the ImageGrab backend, which is the only
engine that natively serves a multi-monitor rectangle — the
frame dict says "imagegrab" so the caller knows. A bbox
outside the virtual screen is refused, never clamped.

``virtual_screen_bounds()`` is the one size probe: the union
of the selected backend's outputs, or None — no caller grabs
a full frame just to measure the screen any more.

Boundaries, pinned by design (not oversights):
* ``core/platform/macos.py`` / ``linux.py`` keep their own
  ImageGrab screenshot hooks: they ARE the platform backend
  seam (v5.50 items 41/42), the OS layer — the owner sits
  above them, not around them.
* The w5 ladder (``core/w5_wiring.py`` resolve/select) is a
  REPORTING layer (which bake-off rung would serve), not a
  grab site; it does not route captures and this module does
  not replace it.
* The ImageGrab backend's loop is repeated one-shot grabs in
  a daemon thread: it keeps the latest frame, it does not
  promise the target rate (a GDI grab takes ~100 ms).
* On non-Windows the ImageGrab backend measures the screen
  with one probe grab (a full grab whose pixels are
  discarded — the only size source in the tree on X11), so a
  one-shot grab there costs two grabs, not one. The Windows
  host (the product's host) measures from the monitor list
  and pays nothing extra.

What DXcam adds: Desktop Duplication frames (the OS hands
over only changed rectangles), per-output cameras, region
grabs, and a threaded capture loop with a target FPS — the
"see my screen" primitive the B5 vision path and the
see-my-working roadmap step call. This module is the new
driver surface for screen frames. It does NOT rewire
``capture_native_image`` (its ImageGrab path stays exactly
as it is) and does NOT change what B5 does with a frame
(vision analysis) — only where a frame CAN come from. The
bake-off winner decision stays open: live Windows trials
are still owed, and a trial cannot declare a winner on
Linux probe data.

LOPHOLE FAMILY — "a screenshot that shows the wrong screen"
-----------------------------------------------------------
* A grab that returns a STALE frame (the last frame from
  before the screen changed, presented as current).
* A grab of the WRONG monitor (asked for monitor 2, got 1).
* A region grab that silently CLAMPS to a different
  rectangle (asked for a rectangle partly off-screen, got
  another one back).
* A grab that FAILS and returns a black/empty frame as if
  it worked.
* A grab loop that BLOCKS the machine (an uncapped capture
  loop eating the CPU).

ONE design closes the class: every capture goes through
this module; every frame carries its capture timestamp and
monitor id (a frame is never returned without them); a
``grab()`` is FRESH (captured at call time with
``new_frame_only=True`` — DXcam's cached-frame fallback is
never used for it); monitor and region are validated BEFORE
the grab (an unknown monitor or a region outside the
monitor is refused with the reason, never silently
re-targeted or clamped); a failed grab returns an honest
failure (never a black frame, never an empty image — a
black screen is a VALID frame and is returned as ok; a
failure is a dict, never pixels); a continuous capture is
BOUNDED (a frame-rate cap and a duration cap, both stated).
``latest_frame()`` is explicitly the latest buffered frame
and says so (``"source": "latest-buffered"`` with its own
timestamp) — it is never presented as a fresh grab.

Rejected alternatives (recorded):
* Returning DXcam's cached frame as current (``grab`` with
  ``new_frame_only=False`` reuses the last frame for the
  same region — stale is a lie).
* Silent monitor fallback (asked for 2, got 1 — the B-D1
  window wrapper's primary fallback is right for windows,
  wrong for pixels).
* Silent region clamping (asked for a rectangle, got
  another — the caller asked for those pixels).
* Black-frame-as-success (a failure that looks like a
  screenshot).
* An uncapped capture loop (no rate/duration bound — a
  runaway thread eating the machine).

DEPENDENCY (APPROVED — parent, 2026-11-09)
-------------------------------------------
DXcam 0.3.0, MIT (sdist LICENSE file, Copyright (c) 2022
Rain; PKG-INFO License-Expression: MIT — read from the
0.3.0 sdist 2026-11-09, matching the pilot record).
Declared as ``dxcam>=0.3.0; sys_platform == 'win32'`` in
requirements.txt + ``dxcam==0.3.0`` in requirements.lock +
a THIRD_PARTY_LICENSES.md row (APPROVED new runtime
dependency — parent, 2026-11-09). The B-D5 docstring's
PROPOSED marker was stale and is corrected here (GAPS-19):
the parent ruled it on 2026-11-09; the declaration landed
with the ruling. Transitives: comtypes +
numpy, BOTH already declared / in the tree (numpy 2.5.4);
no GPL anywhere. The ``cv2`` processor backend is NOT
used — the wrapper passes ``processor_backend="numpy"``,
so opencv-python is never required. Weight, measured
2026-11-09 from the PyPI sdist (there is NO wheel for
0.3.0 — sdist-only, it builds from source on install):
sdist 48,742 B, unpacked 219,345 B (~214 KB). No weight
concern. The Windows build machine builds from the sdist;
``requires-python >= 3.10``, the tree is 3.12.

The engines are DXcam (real Desktop Duplication
frames) first and Pillow ImageGrab second (the GAPS-19
fallback backend, same protocol, GDI frames). On
non-Windows, or when DXcam is absent, every call is served
by the ImageGrab backend where a display exists, and fails
honestly (never pixels) where none does — the Linux lab
runs the logic against an injected fake backend (see the
backend protocol below) or the real ImageGrab backend; the
real-Windows leg (real frames at 240 Hz on his machine) is
a field leg, owed, not this batch.

BACKEND PROTOCOL (what a backend must provide)
----------------------------------------------
A backend is any object with these methods; the real ones are
``_DxcamBackend`` (DXcam, lazy-imported) and
``_ImageGrabBackend`` (Pillow ImageGrab, lazy-imported), the
tests and the prover inject a fake with the same shape:

* ``backend_name`` -> "dxcam" | "imagegrab" (an injected
  backend without the attribute reports as "injected").
* ``outputs()`` -> list of dicts, one per monitor:
  {"index": int, "x": int, "y": int, "width": int,
  "height": int, "primary": bool}. Geometry in virtual-
  screen pixels; the index is the CANONICAL monitor index
  (primary-first, 1-based — Phase 10b, item 28e). It is NOT
  the DXcam output_idx: DXcam numbers outputs 0-based, so
  ``_make_camera`` converts (``output_idx = index - 1``) at
  the single DXcam call site; the ImageGrab backend matches
  by the same canonical index.
* ``grab_frame(output, region)`` -> numpy array (H, W, 3)
  RGB uint8, FRESH (the backend must not return a cached
  frame), or None when no new frame is available. Region
  is monitor-relative (left, top, right, bottom), already
  validated by the wrapper.
* ``grab_virtual(bbox)`` -> numpy array (H, W, 3) RGB uint8
  for a VIRTUAL-screen bbox (left, top, right, bottom), or
  the whole virtual desktop when bbox is None. Only the
  ImageGrab backend implements this natively (it is the
  multi-monitor path); ``grab_virtual`` in this module calls
  it for a bbox spanning monitors.
* ``start_loop(output, region, target_fps)`` -> None.
* ``latest_loop_frame()`` -> (array, timestamp) or None.
* ``stop_loop()`` -> None.
* ``is_loop_running()`` -> bool.

A backend raises ``CaptureFailed`` when a grab or the loop
fails in a way the wrapper should report honestly; any
other backend failure propagates as the exception it is,
and the wrapper turns it into an honest failure dict —
never a success claim, never pixels.

Public functions take an optional ``backend`` (None = the
real selection: DXcam, else ImageGrab). An explicitly
injected backend IS the engine under test, so the
platform/DXcam availability check is skipped for it — the
suite and the prover run the logic on the fake while the
real backend is honestly unavailable on this machine.

A frame dict is {"ok", "frame", "timestamp", "monitor",
"region", "width", "height", "source", "reason", "backend"}.
``frame`` is a numpy RGB array (H, W, 3) uint8 — the
currency DXcam returns natively (``output_color="RGB"``),
and the tree already has numpy; ``frame_to_pil`` converts
one to the Pillow image the vision path consumes.
``timestamp`` is time.monotonic() seconds at capture (a
clock object with ``monotonic()``/``sleep()`` may be
injected for tests; the default is real time).
``source`` is "fresh-grab" or "latest-buffered".
``backend`` is the engine that served the frame ("dxcam",
"imagegrab", or "injected"); "monitor" is the monitor index
for a single-monitor grab and None for a multi-monitor
virtual grab, whose "region" is the virtual bbox.
"""

from __future__ import annotations

import sys
import threading
import time

# A loop that asks for more than this is refused, never
# silently slowed — the caller asked for a rate the design
# does not run.
MAX_TARGET_FPS = 240
MIN_TARGET_FPS = 1
# A single bounded collection never runs longer than this.
MAX_COLLECT_SECONDS = 3600.0
MAX_COLLECT_FRAMES = 10000


class _EngineUnavailable(Exception):
    """DXcam (or Windows) is not available for real capture."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class CaptureFailed(Exception):
    """A backend grab/loop failure the wrapper reports honestly."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


# ----------------------------------------------------------------
# Clock (real time by default; a fake clock drives the loop
# in tests without any real waiting)
# ----------------------------------------------------------------

class _RealClock:
    """time.monotonic / time.sleep, as an object."""

    @staticmethod
    def monotonic() -> float:
        return time.monotonic()

    @staticmethod
    def sleep(seconds: float) -> None:
        time.sleep(seconds)


# ----------------------------------------------------------------
# Engine availability (real backend only)
# ----------------------------------------------------------------

def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _real_backend():
    """The real DXcam backend, or raise _EngineUnavailable
    naming what is missing. DXcam is imported lazily, here —
    importing THIS module never touches it (the sympy pattern)."""
    if not _is_windows():
        raise _EngineUnavailable(
            "screen capture needs Windows Desktop Duplication "
            "(DXcam) — this system is not Windows")
    try:
        import dxcam  # noqa: F401 — the import IS the probe
    except ImportError as e:
        raise _EngineUnavailable(
            "DXcam is not available in this build of VYUK — "
            f"the capture part didn't make it into the package ({e})"
        ) from e
    return _DxcamBackend()


def _imagegrab_module():
    """The Pillow ImageGrab module, or raise _EngineUnavailable.
    The test seam for the ImageGrab backend: patch this
    function to stand in a fake grab (the suite and the prover
    do), never the backend class itself."""
    try:
        from PIL import ImageGrab
    except ImportError as e:
        raise _EngineUnavailable(
            "Pillow ImageGrab is not available in this build of "
            f"VYUK — the image part didn't make it into the package ({e})"
        ) from e
    return ImageGrab


#: Phase 10a (D2): the auto-selected backend, memoised per
#: process. Backend selection is deterministic for the life of
#: a process (DXcam is either installed or it is not), so
#: re-deciding it per grab is pure overhead with no
#: information gained. The per-call ``outputs()`` monitor
#: enumeration is NOT cached — monitors can change, and a
#: stale monitor table is a wrong click, not a slow one.
#: The cache is keyed on the probe functions themselves, so a
#: test that patches ``_real_backend`` / ``_imagegrab_module``
#: never reads a stale selection; ``invalidate_backend_cache``
#: drops it when a grab raises an engine error. It is ALSO
#: keyed on the name of the serving platform backend (M1):
#: a process that switches the serving backend from
#: ImageGrab-land to darwin must not keep the memoised
#: ImageGrab selection — that was Phase 4's three
#: test-order-only failures. On a real Mac the serving
#: backend is always darwin, so the first selection there is
#: the platform backend, unchanged.
_SELECTED_BACKEND = None
_SELECTED_BACKEND_PROBES = None


def invalidate_backend_cache() -> None:
    """Drop the memoised auto-selected backend (D2): the next
    grab re-selects. Called when a grab raises an engine
    error; harmless otherwise."""
    global _SELECTED_BACKEND, _SELECTED_BACKEND_PROBES
    _SELECTED_BACKEND = None
    _SELECTED_BACKEND_PROBES = None


def _select_backend(backend):
    """The backend that serves this call, in order: an
    explicitly injected backend > the platform backend on
    darwin > the real DXcam backend > the ImageGrab fallback
    backend. Raises _EngineUnavailable only when none can be
    built (no DXcam and no Pillow). The auto-selected backend is
    memoised per process (D2); an explicitly injected backend is
    never cached.

    Mac Phase 4a: when a macOS backend serves this process (a
    real Mac, or VYUK_PLATFORM=darwin under test) the platform
    backend serves captures — its preflight denial check runs
    FIRST, so a denied Screen Recording grant refuses instead
    of shipping a wallpaper frame (the ImageGrab fallback
    cannot tell a denied grab from a real one). Linux keeps
    the DXcam/ImageGrab path below."""
    if backend is not None:
        return backend
    global _SELECTED_BACKEND, _SELECTED_BACKEND_PROBES
    # M1: consult the serving backend BEFORE the memoised
    # selection — the cache key includes its name, so a
    # darwin serving backend is never hidden behind an
    # ImageGrab selection memoised under another backend.
    try:
        from ..platform import get_backend as _get_backend

        _serving = _get_backend()
    except Exception:  # noqa: BLE001 — seam failure: legacy path
        _serving = None
    _serving_name = getattr(_serving, "name", "") or ""
    if _serving is not None and _serving_name == "darwin":
        return _PlatformBackend(_serving)
    probes = (_real_backend, _imagegrab_module, _serving_name)
    if (_SELECTED_BACKEND is not None
            and _SELECTED_BACKEND_PROBES == probes):
        return _SELECTED_BACKEND
    try:
        selected = _real_backend()
    except _EngineUnavailable:
        _imagegrab_module()  # raises _EngineUnavailable when Pillow is missing
        selected = _ImageGrabBackend()
    _SELECTED_BACKEND = selected
    _SELECTED_BACKEND_PROBES = probes
    return selected


class _PlatformBackend:
    """Capture through the serving platform backend (Mac Phase
    4a, darwin only).

    ``outputs()`` comes from the backend's display list (a
    backend that cannot list displays falls back to one output
    from the virtual bounds); every frame comes from the
    backend's ``capture_native_image(full_screen=True)`` —
    one full-desktop grab, cropped to the requested region —
    so the denial check, the Retina geometry and the
    foreground-crop rules all live in exactly one place (the
    backend). A denied grant raises CaptureFailed with the
    backend's honest reason (never wallpaper pixels); a
    missing image raises the same way."""

    backend_name = "platform"

    def __init__(self, backend=None):
        if backend is not None:
            self._backend = backend
        else:
            from ..platform import get_backend as _get_backend

            self._backend = _get_backend()
        # M3 (Mac catch-up): the capture-loop state, mirroring
        # _ImageGrabBackend — the reflex loop's start_capture
        # needs a loop, and the platform backend is the only
        # engine on macOS. The loop is repeated one-shot grabs
        # in a daemon thread (one full-desktop ScreenCaptureKit
        # grab per iteration, cropped to the region); it keeps
        # the latest frame and does not promise the target rate
        # — a full-desktop grab is the slow half of the loop,
        # so the loop tops out near the ImageGrab rate, not at
        # DXcam's. The real per-frame cost is a field-check
        # item for M7; the reflex session marks itself degraded
        # for this backend (see reflex_loop.ReflexSession).
        self._loop_thread = None
        self._loop_stop = None
        self._loop_lock = threading.Lock()
        self._loop_latest = None  # (array, timestamp) or None
        self._loop_output = None
        self._loop_region = None
        self._loop_generation = 0

    def outputs(self) -> list:
        displays = None
        try:
            displays = self._backend.list_displays()
        except Exception:  # noqa: BLE001 — fall back to one output
            displays = None
        if displays is not None:
            if not isinstance(displays, (list, tuple)):
                raise CaptureFailed(
                    "could not read the monitor list: the "
                    "display list is not readable")
            out = []
            for d in displays:
                if not isinstance(d, dict):
                    raise CaptureFailed(
                        "could not read the monitor list: a "
                        "display entry is not readable")
                x = _whole_number(d.get("left"))
                y = _whole_number(d.get("top"))
                width = _whole_number(d.get("width"))
                height = _whole_number(d.get("height"))
                if x is None or y is None or width is None \
                        or height is None or width <= 0 \
                        or height <= 0:
                    raise CaptureFailed(
                        "could not read the monitor list: a "
                        "display has unreadable geometry")
                out.append({
                    "x": x, "y": y, "width": width,
                    "height": height,
                    "primary": d.get("primary") is True,
                })
            if out:
                out.sort(key=lambda o: not o["primary"])
                for i, item in enumerate(out):
                    item["index"] = i + 1
                return out
        bounds = None
        try:
            bounds = self._backend.virtual_screen_bounds()
        except Exception:  # noqa: BLE001 — no bounds: no outputs
            bounds = None
        if bounds is None or isinstance(bounds, (str, bytes, dict)) \
                or not hasattr(bounds, "__len__") \
                or len(bounds) != 4:
            raise CaptureFailed(
                "could not read the monitor list: no displays reported")
        values = [_whole_number(v) for v in bounds]
        if any(v is None for v in values) \
                or values[2] <= values[0] or values[3] <= values[1]:
            raise CaptureFailed(
                "could not read the monitor list: no displays reported")
        left, top, right, bottom = values
        return [{"index": 1, "x": left, "y": top,
                 "width": right - left,
                 "height": bottom - top, "primary": True}]

    def _virtual_origin(self):
        try:
            bounds = self._backend.virtual_screen_bounds()
        except Exception:  # noqa: BLE001 — origin unknown: (0, 0)
            return 0, 0
        if bounds is None or isinstance(bounds, (str, bytes, dict)) \
                or not hasattr(bounds, "__len__") \
                or len(bounds) != 4:
            return 0, 0
        x = _whole_number(bounds[0])
        y = _whole_number(bounds[1])
        if x is None or y is None:
            return 0, 0
        return x, y

    def _full_image(self):
        """The whole virtual desktop as an RGB PIL image, or
        raise CaptureFailed with the backend's honest reason."""
        try:
            image, _meta = self._backend.capture_native_image(
                full_screen=True)
        except Exception as exc:  # noqa: BLE001 — denial / failure
            raise CaptureFailed(
                str(exc) or "screen capture failed") from exc
        if image is None:
            raise CaptureFailed("screen capture returned no image")
        try:
            return image.convert("RGB")
        except Exception as exc:  # noqa: BLE001
            raise CaptureFailed(
                "screen capture returned an unreadable image") from exc

    def _crop_array(self, image, left, top, right, bottom):
        import numpy as np

        ox, oy = self._virtual_origin()
        box = (int(left) - ox, int(top) - oy,
               int(right) - ox, int(bottom) - oy)
        if (box[0] < 0 or box[1] < 0 or box[2] > image.width
                or box[3] > image.height or box[2] <= box[0]
                or box[3] <= box[1]):
            raise CaptureFailed(
                "the requested region is outside the captured "
                "desktop frame - the display arrangement may "
                "have changed during the capture")
        return np.asarray(image.crop(box))

    def grab_frame(self, output: int, region):
        outputs = self.outputs()
        out = next((o for o in outputs
                    if o["index"] == int(output)), None)
        if out is None:
            raise CaptureFailed("No monitor %s" % output)
        left, top, right, bottom = (int(v) for v in region)
        image = self._full_image()
        return self._crop_array(
            image, int(out["x"]) + left, int(out["y"]) + top,
            int(out["x"]) + right, int(out["y"]) + bottom)

    def grab_virtual(self, bbox):
        left, top, right, bottom = (int(v) for v in bbox)
        image = self._full_image()
        return self._crop_array(image, left, top, right, bottom)

    def start_loop(self, output: int, region, target_fps: int) -> None:
        if self._loop_thread is not None \
                and self._loop_thread.is_alive():
            raise CaptureFailed(
                "a capture loop is already running — stop it first")
        stop = threading.Event()
        self._loop_stop = stop
        self._loop_output = int(output)
        self._loop_region = tuple(int(v) for v in region)
        self._loop_latest = None
        self._loop_generation += 1
        generation = self._loop_generation

        def _run():
            interval = 1.0 / max(1, int(target_fps))
            while not stop.is_set():
                try:
                    frame = self.grab_frame(self._loop_output,
                                            self._loop_region)
                except Exception:  # noqa: BLE001 — a failed
                    # loop grab keeps the last good frame; the
                    # loop itself never dies on a grab (a denied
                    # grant mid-loop surfaces as a stale frame,
                    # never a crash — the reflex session's
                    # staleness check is the honest signal).
                    frame = None
                if frame is not None and not stop.is_set():
                    with self._loop_lock:
                        if generation == self._loop_generation:
                            self._loop_latest = (
                                frame, time.monotonic())
                stop.wait(interval)

        thread = threading.Thread(target=_run, daemon=True,
                                  name="platform-capture-loop")
        self._loop_thread = thread
        thread.start()

    def latest_loop_frame(self):
        with self._loop_lock:
            return self._loop_latest

    def stop_loop(self) -> None:
        stop, self._loop_stop = self._loop_stop, None
        thread, self._loop_thread = self._loop_thread, None
        self._loop_output = None
        self._loop_region = None
        self._loop_generation += 1
        with self._loop_lock:
            self._loop_latest = None
        if stop is not None:
            stop.set()
        if thread is not None:
            thread.join(timeout=2.0)
            if thread.is_alive():
                raise CaptureFailed(
                    "the capture loop did not stop cleanly - "
                    "its thread is still finishing a grab")

    def is_loop_running(self) -> bool:
        return self._loop_thread is not None \
            and self._loop_thread.is_alive()


def dxcam_available() -> dict:
    """The DXcam engine specifically: {"available", "backend",
    "error"}. False on non-Windows and where DXcam is not
    installed — the owner may still capture through the
    ImageGrab fallback (see engine_status)."""
    try:
        _real_backend()
    except _EngineUnavailable as e:
        return {"available": False, "backend": None,
                "error": e.detail}
    return {"available": True, "backend": "dxcam", "error": None}


def engine_available() -> bool:
    """True when the owner can capture: any backend can be built
    (DXcam, else the ImageGrab fallback). False only when
    neither engine exists on this host — and that is an honest
    answer, not a skip. (GAPS-19: this used to report the DXcam
    engine only; the owner reports the selection now.)"""
    try:
        _select_backend(None)
    except _EngineUnavailable:
        return False
    return True


def engine_status() -> dict:
    """Honest owner report: {"available", "backend", "error"}.
    "backend" names the engine that would serve ("dxcam" or
    "imagegrab"). Building a backend is not a grab: on a
    headless host the status can say available while a grab
    still fails honestly for want of a display."""
    try:
        be = _select_backend(None)
    except _EngineUnavailable as e:
        return {"available": False, "backend": None,
                "error": e.detail}
    return {"available": True,
            "backend": _backend_name(be),
            "error": None}


# ----------------------------------------------------------------
# The real backend — DXcam, and nothing else
# ----------------------------------------------------------------

def _wrapper_outputs(listed, with_device=False) -> list:
    if not isinstance(listed, dict) or listed.get("ok") is not True:
        reason = listed.get("reason") if isinstance(listed, dict) \
            else None
        raise CaptureFailed(
            "could not read the monitor list: "
            + _clean_reason(reason))
    monitors = listed.get("monitors")
    if not isinstance(monitors, (list, tuple)):
        raise CaptureFailed(
            "could not read the monitor list: the monitor "
            "list is not readable")
    out = []
    for m in monitors:
        if not isinstance(m, dict):
            raise CaptureFailed(
                "could not read the monitor list: a monitor "
                "entry is not readable")
        index = _whole_number(m.get("index"))
        x = _whole_number(m.get("left"))
        y = _whole_number(m.get("top"))
        width = _whole_number(m.get("width"))
        height = _whole_number(m.get("height"))
        if index is None or x is None or y is None \
                or width is None or height is None:
            raise CaptureFailed(
                "could not read the monitor list: a monitor "
                "has unreadable geometry")
        item = {
            "index": index, "x": x, "y": y,
            "width": width, "height": height,
            "primary": m.get("primary") is True,
        }
        if with_device:
            device = m.get("name")
            item["device"] = device if isinstance(device, str) \
                else None
        out.append(item)
    return out


class _DxcamBackend:
    """Desktop Duplication frames via DXcam.

    Monitor geometry comes from the B-D1 PyMonCtl wrapper
    (``core/desktop/pywinctl_wrapper.py`` ``monitors()``) —
    the already-approved monitor source — and the DXcam
    output_idx is that monitor's canonical index MINUS ONE
    (canonical indices are 1-based primary-first; DXcam
    numbers outputs 0-based — the conversion lives in
    ``_make_camera``, the single DXcam call site).
    The camera is created per grab (one-shot path) or held
    for a loop; ``output_color="RGB"`` and
    ``processor_backend="numpy"`` so no OpenCV is ever
    required. ``new_frame_only=True`` is passed explicitly
    on every one-shot grab: DXcam's cached-frame fallback
    (``new_frame_only=False``) is never used for a grab.
    """

    backend_name = "dxcam"

    def outputs(self) -> list:
        """Monitor geometry from the PyMonCtl wrapper, device
        name included so a wrong-monitor grab can be diagnosed.
        The index mapping itself, PyMonCtl list order equals
        DXcam output_idx order, is an assumed identity, not a
        verified one: DXcam exposes no output rectangle to
        match by, so a multi-monitor Windows host must still
        verify it live."""
        from .pywinctl_wrapper import monitors as _monitors

        return _wrapper_outputs(_monitors(), with_device=True)

    @staticmethod
    def _make_camera(output: int, region):
        import dxcam

        # Canonical index (1-based primary-first) -> DXcam
        # output_idx (0-based). This is the ONLY place the
        # conversion happens; every other layer speaks the
        # canonical index. A wrong conversion here grabs the
        # wrong monitor on multi-monitor Windows (the L-14
        # class of bug), so it is pinned by test.
        return dxcam.create(
            output_idx=int(output) - 1,
            region=region,
            output_color="RGB",
            processor_backend="numpy",
        )

    def grab_frame(self, output: int, region):
        """One FRESH frame (new_frame_only=True), or None."""
        camera = self._make_camera(output, region)
        try:
            return camera.grab(new_frame_only=True)
        finally:
            try:
                camera.release()
            except Exception:  # noqa: BLE001 — release is
                # best-effort; the grab already returned.
                pass

    def __init__(self):
        self._loop_camera = None

    def start_loop(self, output: int, region, target_fps: int) -> None:
        if self._loop_camera is not None:
            raise CaptureFailed(
                "a capture loop is already running — stop it first")
        camera = self._make_camera(output, region)
        try:
            camera.start(region=region, target_fps=int(target_fps))
        except Exception:
            try:
                camera.release()
            except Exception:  # noqa: BLE001
                pass
            raise
        self._loop_camera = camera

    def latest_loop_frame(self):
        if self._loop_camera is None:
            return None
        got = self._loop_camera.get_latest_frame(with_timestamp=True)
        if got is None:
            return None
        frame, stamp = got
        return frame, float(stamp)

    def stop_loop(self) -> None:
        camera, self._loop_camera = self._loop_camera, None
        if camera is None:
            return
        try:
            camera.stop()
        finally:
            try:
                camera.release()
            except Exception:  # noqa: BLE001
                pass

    def is_loop_running(self) -> bool:
        return self._loop_camera is not None


# ----------------------------------------------------------------
# The fallback backend — Pillow ImageGrab, same protocol
# ----------------------------------------------------------------

class _ImageGrabBackend:
    """GDI frames via Pillow ImageGrab — the fallback backend
    (GAPS-19). The same protocol as the DXcam backend, so the
    wrapper's validation, timestamping and failure contract
    hold whichever engine serves.

    Geometry: on Windows, the same PyMonCtl monitor list the
    DXcam backend uses, so both engines agree on what the
    monitors are; elsewhere, one virtual monitor measured from
    a probe grab (a full grab whose pixels are discarded — the
    only size source in the tree on X11). ``grab_frame``
    translates the monitor-relative region to virtual
    coordinates and grabs with ``all_screens=True`` (with the
    plain-grab fallback for Pillow builds without the
    keyword). ``grab_virtual`` grabs a virtual bbox directly —
    the multi-monitor path, where no per-output camera can
    serve. The loop is repeated one-shot grabs in a daemon
    thread: it keeps the latest frame, it does not promise
    the target rate (a GDI grab takes ~100 ms).
    """

    backend_name = "imagegrab"

    def __init__(self):
        self._size = None  # (width, height), measured once, non-Windows
        self._loop_thread = None
        self._loop_stop = None
        self._loop_lock = threading.Lock()
        self._loop_latest = None  # (array, timestamp) or None
        self._loop_output = None
        self._loop_region = None
        self._loop_generation = 0

    def outputs(self) -> list:
        if _is_windows():
            from .pywinctl_wrapper import monitors as _monitors

            return _wrapper_outputs(_monitors())
        if self._size is None:
            grab = _imagegrab_module()
            with grab.grab() as full:
                width = _whole_number(getattr(full, "width", None))
                height = _whole_number(getattr(full, "height", None))
            if width is None or height is None \
                    or width <= 0 or height <= 0:
                raise CaptureFailed(
                    "could not read the monitor list: the "
                    "display size is not readable")
            self._size = (width, height)
        width, height = self._size
        return [{"index": 1, "x": 0, "y": 0, "width": width,
                 "height": height, "primary": True}]

    @staticmethod
    def _to_array(image):
        """A grabbed PIL image -> a fresh (H, W, 3) RGB uint8
        array. np.array (a copy): the array must survive the
        image it came from."""
        import numpy as np

        if image is None:
            raise CaptureFailed("screen capture returned no image")
        try:
            if image.mode != "RGB":
                image = image.convert("RGB")
            return np.array(image, dtype=np.uint8)
        except CaptureFailed:
            raise
        except Exception as exc:  # noqa: BLE001
            raise CaptureFailed(
                "screen capture returned an unreadable image") from exc

    def _plain_grab(self, grab, bbox, outs):
        primary = next(
            (o for o in outs if int(o["index"]) == 1), None)
        if primary is None or int(primary["x"]) != 0 \
                or int(primary["y"]) != 0 or bbox is None \
                or bbox[0] < 0 or bbox[1] < 0 \
                or bbox[2] > int(primary["width"]) \
                or bbox[3] > int(primary["height"]):
            raise CaptureFailed(
                "this Pillow build cannot grab across screens, "
                "and the requested region is not wholly on the "
                "primary monitor, so the capture is refused "
                "rather than padded with invented pixels")
        return grab.grab(bbox=bbox)

    def grab_frame(self, output: int, region):
        """One FRESH frame for a monitor-relative region."""
        outs = self.outputs()
        out = next((o for o in outs if o["index"] == int(output)),
                   None)
        if out is None:
            raise CaptureFailed(
                f"No monitor {output} — monitors here: "
                f"{[o['index'] for o in outs]}.")
        left, top, right, bottom = (int(v) for v in region)
        bbox = (int(out["x"]) + left, int(out["y"]) + top,
                int(out["x"]) + right, int(out["y"]) + bottom)
        grab = _imagegrab_module()
        try:
            image = grab.grab(bbox=bbox, all_screens=True)
        except TypeError:
            image = self._plain_grab(grab, bbox, outs)
        return self._to_array(image)

    def _refresh_size(self, arr):
        """Tier 5 B-L15: the non-Windows size probe was cached once
        and never refreshed, so a display resize left stale
        geometry for the process lifetime. A grab whose pixels
        disagree with the cached size re-measures it (the grab
        already happened — the refresh costs nothing)."""
        try:
            h, w = int(arr.shape[0]), int(arr.shape[1])
        except Exception:  # noqa: BLE001 — shape unreadable: keep cache
            return arr
        if self._size is None or tuple(self._size) != (w, h):
            self._size = (w, h)
        return arr

    def grab_virtual(self, bbox):
        """One FRESH frame for a virtual-screen bbox, or the
        whole virtual desktop when bbox is None. The only
        engine that serves a multi-monitor rectangle."""
        grab = _imagegrab_module()
        try:
            if bbox is None:
                image = grab.grab(all_screens=True)
            else:
                image = grab.grab(bbox=bbox, all_screens=True)
        except TypeError:
            outs = self.outputs()
            if bbox is None:
                bounds = _virtual_bounds(outs)
                image = self._plain_grab(grab, bounds, outs)
            else:
                image = self._plain_grab(grab, bbox, outs)
        arr = self._to_array(image)
        # Tier 5 B-L15: only a FULL grab re-measures the cached
        # non-Windows size (a region grab's size is not the screen
        # size); a full grab whose pixels disagree with the cache
        # means the display resized, so refresh the cache.
        if bbox is None:
            return self._refresh_size(arr)
        return arr

    def start_loop(self, output: int, region, target_fps: int) -> None:
        if self._loop_thread is not None \
                and self._loop_thread.is_alive():
            raise CaptureFailed(
                "a capture loop is already running — stop it first")
        stop = threading.Event()
        self._loop_stop = stop
        self._loop_output = int(output)
        self._loop_region = tuple(int(v) for v in region)
        self._loop_latest = None
        self._loop_generation += 1
        generation = self._loop_generation

        def _run():
            interval = 1.0 / max(1, int(target_fps))
            while not stop.is_set():
                try:
                    frame = self.grab_frame(self._loop_output,
                                            self._loop_region)
                except Exception:  # noqa: BLE001 — a failed
                    # loop grab keeps the last good frame; the
                    # loop itself never dies on a grab.
                    frame = None
                if frame is not None and not stop.is_set():
                    with self._loop_lock:
                        if generation == self._loop_generation:
                            self._loop_latest = (
                                frame, time.monotonic())
                stop.wait(interval)

        thread = threading.Thread(target=_run, daemon=True,
                                  name="imagegrab-capture-loop")
        self._loop_thread = thread
        thread.start()

    def latest_loop_frame(self):
        with self._loop_lock:
            return self._loop_latest

    def stop_loop(self) -> None:
        stop, self._loop_stop = self._loop_stop, None
        thread, self._loop_thread = self._loop_thread, None
        self._loop_output = None
        self._loop_region = None
        self._loop_generation += 1
        with self._loop_lock:
            self._loop_latest = None
        if stop is not None:
            stop.set()
        if thread is not None:
            thread.join(timeout=2.0)
            if thread.is_alive():
                raise CaptureFailed(
                    "the capture loop did not stop cleanly - "
                    "its thread is still finishing a grab")

    def is_loop_running(self) -> bool:
        return self._loop_thread is not None \
            and self._loop_thread.is_alive()


# ----------------------------------------------------------------
# Shared helpers
# ----------------------------------------------------------------

def _clock_or_real(clock):
    return clock if clock is not None else _RealClock()


def _whole_number(value):
    """An int for a whole-number value, else None. Bools, NaN,
    infinities and fractional numbers are not whole numbers;
    an integral float or digit string is. Magnitudes past a
    billion are refused too: no monitor, region or rate is
    that large, and echoing a several-thousand-digit value
    into a refusal message raises instead of refusing."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if abs(value) <= 1_000_000_000 else None
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        if abs(value) > 1_000_000_000:
            return None
        return int(value) if float(value).is_integer() else None
    if isinstance(value, str):
        text = value.strip()
        if len(text) <= 11 and text.lstrip("+-").isdigit():
            parsed = int(text)
            return parsed if abs(parsed) <= 1_000_000_000 else None
        return None
    try:
        import numbers

        if isinstance(value, numbers.Integral):
            parsed = int(value)
            return parsed if abs(parsed) <= 1_000_000_000 else None
    except Exception:  # noqa: BLE001
        return None
    return None


def _short_repr(value) -> str:
    if isinstance(value, (list, tuple, set, frozenset, dict)) \
            and len(value) > 8:
        return f"<{type(value).__name__} of {len(value)} items>"
    if isinstance(value, str) and len(value) > 200:
        value = value[:200]
    try:
        text = repr(value)
    except Exception:  # noqa: BLE001
        text = f"<{type(value).__name__} value>"
    text = " ".join(text.split())
    if len(text) > 120:
        text = text[:117] + "..."
    return text


def _strip_hidden(text: str) -> str:
    import unicodedata

    return "".join(
        ch for ch in text
        if unicodedata.category(ch) not in ("Cf", "Cc", "Cs"))


def _clean_reason(reason) -> str:
    if not isinstance(reason, str) or not reason.strip():
        return "capture failed for an unreadable reason"
    text = " ".join(_strip_hidden(reason).split())
    if not text:
        return "capture failed for an unreadable reason"
    if len(text) > 500:
        text = text[:497] + "..."
    return text


def _backend_name(backend) -> str:
    name = getattr(backend, "backend_name", "injected")
    if isinstance(name, str) and name.strip():
        cleaned = " ".join(_strip_hidden(name).split())[:64]
        if cleaned:
            return cleaned
    return "injected"


def _valid_stamp(value, allow_zero=False):
    if isinstance(value, bool) \
            or not isinstance(value, (int, float)):
        return None
    stamp = float(value)
    if stamp != stamp or stamp in (float("inf"), float("-inf")) \
            or stamp < 0 or (stamp == 0 and not allow_zero):
        return None
    return stamp


def _clock_stamp(clock):
    try:
        return _valid_stamp(clock.monotonic(), allow_zero=True)
    except Exception:  # noqa: BLE001
        return None


def _sanitize_outputs(outputs):
    """(outputs, error): backend monitor dicts with whole-number
    geometry, positive size and unique indices, or a refusal.
    A malformed entry is never dropped silently: dropping one
    renumbers the spoken monitor shorthand, so a later index
    could grab a different physical display."""
    if not isinstance(outputs, (list, tuple)):
        return None, "Could not read the monitor list: not a list."
    if len(outputs) > 64:
        return None, ("Could not read the monitor list: "
                      f"{len(outputs)} monitors reported, which "
                      "is not a believable display count, so no "
                      "index can be trusted.")
    clean = []
    seen = set()
    for entry in outputs:
        if not isinstance(entry, dict):
            return None, ("Could not read the monitor list: "
                          "a monitor entry is not readable.")
        index = _whole_number(entry.get("index"))
        x = _whole_number(entry.get("x"))
        y = _whole_number(entry.get("y"))
        width = _whole_number(entry.get("width"))
        height = _whole_number(entry.get("height"))
        if (index is None or index < 1 or x is None or y is None
                or width is None or height is None
                or width <= 0 or height <= 0
                or width > 200_000 or height > 200_000
                or abs(x) > 1_000_000 or abs(y) > 1_000_000):
            return None, ("Could not read the monitor list: "
                          "a monitor has unreadable geometry.")
        if index in seen:
            return None, ("Could not read the monitor list: "
                          f"monitor index {index} is reported "
                          "twice, so no index can be trusted.")
        seen.add(index)
        item = dict(entry)
        item.update({"index": index, "x": x, "y": y,
                     "width": width, "height": height,
                     "primary": entry.get("primary") is True})
        clean.append(item)
    primaries = [o["index"] for o in clean if o["primary"]]
    if len(primaries) > 1:
        return None, ("Could not read the monitor list: "
                      "more than one monitor is reported as "
                      "primary, so no index can be trusted.")
    if primaries and primaries[0] != 1 and 1 in seen:
        return None, ("Could not read the monitor list: "
                      f"monitor {primaries[0]} is reported as "
                      "primary while monitor 1 is not, which "
                      "contradicts the primary-first numbering, "
                      "so no index can be trusted.")
    if clean and seen != set(range(1, len(clean) + 1)):
        return None, ("Could not read the monitor list: "
                      f"monitor indices {sorted(seen)} are not "
                      "the canonical 1..n numbering, so no "
                      "index can be trusted.")
    return clean, None


def _outputs_or_error(backend):
    outputs, err = _sanitize_outputs(backend.outputs())
    if err:
        raise CaptureFailed(err)
    return outputs


def _virtual_bounds(outputs: list):
    """(left, top, right, bottom) of the union of the outputs,
    or None when there are none."""
    if not outputs:
        return None
    return (min(int(o["x"]) for o in outputs),
            min(int(o["y"]) for o in outputs),
            max(int(o["x"]) + int(o["width"]) for o in outputs),
            max(int(o["y"]) + int(o["height"]) for o in outputs))


def _rects_overlap(a, b) -> bool:
    """True when rectangles a and b (left, top, right, bottom)
    share at least one pixel."""
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _bbox_covered(outputs: list, bbox) -> bool:
    """True when every pixel of bbox lies on some monitor.
    A rectangle spanning the dead gap between displays has
    no pixels there; the engine would pad it black and the
    frame would present invented pixels as the screen."""
    remaining = [tuple(bbox)]
    for out in outputs:
        rect = (int(out["x"]), int(out["y"]),
                int(out["x"]) + int(out["width"]),
                int(out["y"]) + int(out["height"]))
        nxt = []
        for box in remaining:
            if not _rects_overlap(box, rect):
                nxt.append(box)
                continue
            if box[0] < rect[0]:
                nxt.append((box[0], box[1], rect[0], box[3]))
            if rect[2] < box[2]:
                nxt.append((rect[2], box[1], box[2], box[3]))
            mid_l = max(box[0], rect[0])
            mid_r = min(box[2], rect[2])
            if box[1] < rect[1]:
                nxt.append((mid_l, box[1], mid_r, rect[1]))
            if rect[3] < box[3]:
                nxt.append((mid_l, rect[3], mid_r, box[3]))
        remaining = nxt
        if not remaining:
            return True
    return not remaining


def _validate_virtual_bbox(outputs: list, bbox):
    """A virtual-screen bbox (left, top, right, bottom), fully
    inside the virtual desktop — or a refusal. Never clamped:
    the caller asked for those pixels."""
    if isinstance(bbox, (str, bytes, dict, set, frozenset)) \
            or not hasattr(bbox, "__len__") or len(bbox) != 4:
        return None, (
            "Region must be (left, top, right, bottom) whole "
            f"numbers (got {_short_repr(bbox)}).")
    values = [_whole_number(v) for v in bbox]
    if any(v is None for v in values):
        return None, (
            "Region must be (left, top, right, bottom) whole "
            f"numbers (got {_short_repr(bbox)}).")
    left, top, right, bottom = values
    bounds = _virtual_bounds(outputs)
    if bounds is None:
        return None, "Could not read the monitor list: no monitors reported."
    if left < bounds[0] or top < bounds[1] \
            or right <= left or bottom <= top:
        return None, (
            f"Region {(left, top, right, bottom)} is not "
            "a rectangle inside the virtual screen "
            f"{bounds} (left < right and top < bottom, "
            "from the virtual origin).")
    if right > bounds[2] or bottom > bounds[3]:
        return None, (
            f"Region {(left, top, right, bottom)} is outside "
            f"the virtual screen {bounds} — it is refused, "
            "never clamped.")
    return (left, top, right, bottom), None


def _fail(reason: str, backend=None, **extra) -> dict:
    out = {"ok": False, "frame": None, "timestamp": None,
           "monitor": None, "region": None, "width": None,
           "height": None, "source": None,
           "reason": _clean_reason(reason),
           "backend": backend}
    out.update(extra)
    return out


def _capture_block_reason(bbox=None, full_screen=False) -> str | None:
    """Tier 5 B-H01: the sensitive-window denylist + the PF-17
    user exclusion list, checked by the capture OWNER before any
    grab. Returns the honest refusal reason, else None.

    The built-in denylist (core/capture_guard.
    foreground_capture_block) runs first; the user list
    (core/vision_exclusions.user_exclusion_block, process/title
    plus the capture region when `bbox` is given) extends it.
    Never raises. A region capture never blocks on an unknown
    foreground; a full_screen capture (the whole virtual
    desktop, Batch 6 F-42) checks every visible window across
    monitors and fails closed when neither the foreground nor
    the window list can be read. The guard runs for injected
    backends too: the backend seam changes which engine serves
    the frame, never whether the foreground may be captured."""
    try:
        from ..capture_guard import foreground_capture_block

        blocked = foreground_capture_block(
            full_screen=full_screen, bbox=bbox)
    except Exception:  # noqa: BLE001 — an unreadable denylist
        return ("capture refused - VYUK could not check the "
                "sensitive-window denylist, so it will not "
                "capture until that check works again.")
    if blocked is not None:
        if isinstance(blocked, str) and blocked.strip():
            return _clean_reason(blocked)
        return ("capture refused - VYUK could not check the "
                "sensitive-window denylist, so it will not "
                "capture until that check works again.")
    try:
        from ..vision_exclusions import (
            foreground_probe, load_exclusions,
            user_exclusion_block)

        proc, title = foreground_probe()
        rules = load_exclusions()
        blocked = user_exclusion_block(proc, title, bbox, rules)
        if blocked is None and (full_screen or bbox is not None):
            from ..capture_guard import (
                visible_windows_rects_info)

            windows = visible_windows_rects_info()
            if windows is None:
                blocked = (
                    "capture refused - VYUK could not tell "
                    "which windows are open, so it cannot "
                    "check your capture exclusion list before "
                    "this capture.")
            else:
                for win_proc, win_title, rect in windows:
                    if not full_screen and rect is not None \
                            and bbox is not None and (
                                rect[2] <= bbox[0]
                                or rect[0] >= bbox[2]
                                or rect[3] <= bbox[1]
                                or rect[1] >= bbox[3]):
                        continue
                    blocked = user_exclusion_block(
                        win_proc, win_title, None, rules)
                    if blocked is not None:
                        break
    except Exception:  # noqa: BLE001 — an unreadable exclusion
        return ("capture refused - VYUK could not check your "
                "capture exclusion list, so it will not "
                "capture until that check works again.")
    if blocked is None:
        return None
    if isinstance(blocked, str) and blocked.strip():
        return _clean_reason(blocked)
    return ("capture refused - VYUK could not check your "
            "capture exclusion list, so it will not "
            "capture until that check works again.")


def _check_frame(frame, what: str):
    """A grabbed array is a real frame, or it is a failure.
    A BLACK frame is a valid frame (a black screen is real
    pixels) — only a missing/empty/misshapen array fails.
    The wrapper never fabricates pixels: a failure is a dict,
    never an array."""
    if frame is None:
        return None, f"{what} returned no frame"
    try:
        import numpy as np

        arr = np.asarray(frame)
    except Exception as e:  # noqa: BLE001
        return None, f"{what} returned an unreadable frame: {e}"
    if arr.ndim != 3 or arr.shape[2] != 3:
        return None, (
            f"{what} returned a frame with shape {arr.shape} — "
            "expected (height, width, 3) RGB")
    if arr.shape[0] <= 0 or arr.shape[1] <= 0:
        return None, f"{what} returned an empty frame {arr.shape}"
    if arr.dtype != np.uint8:
        return None, (
            f"{what} returned a frame with dtype {arr.dtype} - "
            "expected uint8 RGB; converting it would wrap "
            "out-of-range values into wrong pixels")
    return arr, None


def _check_frame_size(arr, rect, what: str):
    """The frame's pixels are exactly the rectangle asked for,
    or it is a failure. A monitor unplugged or resized between
    validation and grab, or an engine ignoring the region,
    returns a different-sized frame whose coordinates would
    silently map wrong downstream."""
    width = int(rect[2]) - int(rect[0])
    height = int(rect[3]) - int(rect[1])
    if int(arr.shape[1]) != width or int(arr.shape[0]) != height:
        return (f"{what} returned a {int(arr.shape[1])}x"
                f"{int(arr.shape[0])} frame for a {width}x{height} "
                "region - the display arrangement may have "
                "changed during the capture, so the frame is "
                "refused rather than mapped wrong")
    return None


def _validate_monitor(outputs: list, monitor):
    """The monitor index, or a refusal naming it. Never a
    silent fallback to another monitor."""
    parsed = _whole_number(monitor)
    if parsed is None:
        return None, (
            "Monitor must be a whole number "
            f"(got {_short_repr(monitor)}).")
    monitor = parsed
    known = [o["index"] for o in outputs]
    if monitor not in known:
        return None, (
            f"No monitor {monitor} — monitors here: {known}.")
    return monitor, None


def _validate_region(outputs: list, monitor: int, region):
    """A monitor-relative region (left, top, right, bottom),
    fully inside the monitor — or a refusal. Never clamped:
    the caller asked for those pixels."""
    if region is None:
        out = next(o for o in outputs if o["index"] == monitor)
        return (0, 0, int(out["width"]), int(out["height"])), None
    if isinstance(region, (str, bytes, dict, set, frozenset)) \
            or not hasattr(region, "__len__") or len(region) != 4:
        return None, (
            "Region must be (left, top, right, bottom) whole "
            f"numbers (got {_short_repr(region)}).")
    values = [_whole_number(v) for v in region]
    if any(v is None for v in values):
        return None, (
            "Region must be (left, top, right, bottom) whole "
            f"numbers (got {_short_repr(region)}).")
    left, top, right, bottom = values
    out = next(o for o in outputs if o["index"] == monitor)
    width, height = int(out["width"]), int(out["height"])
    if left < 0 or top < 0 or right <= left or bottom <= top:
        return None, (
            f"Region {tuple((left, top, right, bottom))} is not "
            "a rectangle (left < right and top < bottom, "
            "from 0).")
    if right > width or bottom > height:
        return None, (
            f"Region {(left, top, right, bottom)} is outside "
            f"monitor {monitor} ({width}x{height}) — it is "
            "refused, never clamped.")
    return (left, top, right, bottom), None


def _frame_dict(arr, timestamp, monitor, region, source, backend) -> dict:
    return {"ok": True, "frame": arr, "timestamp": float(timestamp),
            "monitor": monitor, "region": region,
            "width": int(arr.shape[1]), "height": int(arr.shape[0]),
            "source": source, "reason": "", "backend": backend}


def _fresh_frame_dict(arr, clock, monitor, region, backend) -> dict:
    stamp = _clock_stamp(clock)
    if stamp is None:
        return _fail(
            "the capture clock returned an unreadable time, so "
            "the frame's freshness cannot be trusted",
            backend=backend, monitor=monitor, region=region)
    return _frame_dict(arr, stamp, monitor, region,
                       "fresh-grab", backend)


def frame_to_pil(frame):
    """A captured RGB array -> the Pillow image the vision path
    consumes. Validates the shape first; a bad array raises
    ValueError rather than producing a wrong image."""
    arr, err = _check_frame(frame, "frame_to_pil")
    if err:
        raise ValueError(err)
    from PIL import Image

    return Image.fromarray(arr.astype("uint8"), "RGB")


# ----------------------------------------------------------------
# Monitors
# ----------------------------------------------------------------

def list_monitors(backend=None) -> dict:
    """Every monitor the owner can capture, with geometry:
    {"ok", "monitors": [{index, x, y, width, height,
    primary}], "reason"}."""
    try:
        be = _select_backend(backend)
        outputs = _outputs_or_error(be)
    except _EngineUnavailable as e:
        return {"ok": False, "monitors": [],
                "reason": _clean_reason(e.detail)}
    except CaptureFailed as e:
        return {"ok": False, "monitors": [],
                "reason": _clean_reason(e.detail)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "monitors": [],
                "reason": _clean_reason(
                    f"Could not read the monitor list: {e}")}
    if not outputs:
        return {"ok": False, "monitors": [],
                "reason": "Could not read the monitor list: "
                          "no monitors reported."}
    monitors = [{
        "index": int(o["index"]), "x": int(o["x"]),
        "y": int(o["y"]), "width": int(o["width"]),
        "height": int(o["height"]),
        "primary": o.get("primary") is True,
    } for o in outputs]
    return {"ok": True, "monitors": monitors, "reason": ""}


# ----------------------------------------------------------------
# One fresh frame
# ----------------------------------------------------------------

def _recheck_blocked(vbox, full_screen=False):
    return _capture_block_reason(vbox, full_screen=full_screen)


def grab(monitor: int = 1, region=None, backend=None,
         clock=None) -> dict:
    """One FRESH frame from one monitor (optionally a region
    of it). ``monitor`` is the CANONICAL monitor index
    (primary-first, 1-based — Phase 10b, item 28e); the
    default 1 IS the primary monitor, which is always index 1
    under the canonical convention. The frame is captured at
    call time with ``new_frame_only=True`` — never a cached
    frame from an earlier call. Returns a frame dict (see the
    module docstring); a failed grab is ok False with the
    reason, never pixels."""
    now = _clock_or_real(clock)
    try:
        be = _select_backend(backend)
        outputs = _outputs_or_error(be)
    except _EngineUnavailable as e:
        return _fail(f"engine_unavailable: {e.detail}")
    except Exception as e:  # noqa: BLE001
        return _fail(f"Could not read the monitor list: {e}")
    name = _backend_name(be)
    monitor, err = _validate_monitor(outputs, monitor)
    if err:
        return _fail(err, backend=name)
    region, err = _validate_region(outputs, monitor, region)
    if err:
        return _fail(err, backend=name, monitor=monitor)
    # Tier 5 B-H01: denylist + user exclusions before any pixels
    # are grabbed (the monitor origin translates the region to
    # virtual-screen coordinates for the region-exclusion check).
    out = next(o for o in outputs if o["index"] == monitor)
    vbox = (int(out["x"]) + region[0], int(out["y"]) + region[1],
            int(out["x"]) + region[2], int(out["y"]) + region[3])
    blocked = _capture_block_reason(vbox)
    if blocked is not None:
        return _fail(blocked, backend=name, monitor=monitor,
                     region=region)
    try:
        raw = be.grab_frame(monitor, region)
    except CaptureFailed as e:
        if backend is None:  # D2: an engine error voids the cache
            invalidate_backend_cache()
        return _fail(e.detail, backend=name, monitor=monitor,
                     region=region)
    except Exception as e:  # noqa: BLE001
        if backend is None:  # D2: an engine error voids the cache
            invalidate_backend_cache()
        return _fail(f"Could not grab a frame: {type(e).__name__}: {e}",
                     backend=name, monitor=monitor, region=region)
    arr, err = _check_frame(raw, "grab")
    if err:
        return _fail(err + " — no new frame was available",
                     backend=name, monitor=monitor, region=region)
    err = _check_frame_size(arr, region, "grab")
    if err:
        return _fail(err, backend=name, monitor=monitor,
                     region=region)
    blocked = _recheck_blocked(vbox)
    if blocked is not None:
        return _fail(blocked, backend=name, monitor=monitor,
                     region=region)
    return _fresh_frame_dict(arr, now, monitor, region, name)


# ----------------------------------------------------------------
# One fresh frame, virtual-screen coordinates
# ----------------------------------------------------------------

def grab_virtual(bbox=None, backend=None, clock=None) -> dict:
    """One FRESH frame for a VIRTUAL-screen bbox (left, top,
    right, bottom), or the whole virtual desktop when bbox is
    None. This is the entry every caller in the tree uses:
    the vision path, the skills capture tools, the hands
    seam and the social-send guard all speak virtual pixels.

    A bbox inside ONE monitor is grabbed from that monitor
    through the selected backend (the DXcam fast path when
    DXcam serves). A bbox spanning monitors — including the
    whole virtual desktop on a multi-monitor host — is
    grabbed through the ImageGrab backend, the only engine
    that natively serves a multi-monitor rectangle (on darwin
    the platform backend serves it instead — see
    _PlatformBackend). A bbox outside the virtual screen is
    refused, never clamped. Returns a frame dict
    (see the module docstring); a failed grab is ok False
    with the reason, never pixels."""
    now = _clock_or_real(clock)
    try:
        be = _select_backend(backend)
        outputs = _outputs_or_error(be)
    except _EngineUnavailable as e:
        return _fail(f"engine_unavailable: {e.detail}")
    except Exception as e:  # noqa: BLE001
        return _fail(f"Could not read the monitor list: {e}")
    name = _backend_name(be)
    if bbox is None:
        vbox = _virtual_bounds(outputs)
        if vbox is None:
            return _fail("Could not read the monitor list: "
                         "no monitors reported", backend=name)
    else:
        vbox, err = _validate_virtual_bbox(outputs, bbox)
        if err:
            return _fail(err, backend=name)
    # Tier 5 B-H01: denylist + user exclusions before any pixels
    # are grabbed (None bbox = the whole virtual desktop, so the
    # region check runs against the virtual bounds themselves).
    blocked = _capture_block_reason(
        vbox, full_screen=bbox is None)
    if blocked is not None:
        return _fail(blocked, backend=name)
    hit = [o for o in outputs
           if _rects_overlap(vbox, (int(o["x"]), int(o["y"]),
                                    int(o["x"]) + int(o["width"]),
                                    int(o["y"]) + int(o["height"])))]
    if bbox is not None and not _bbox_covered(outputs, vbox):
        return _fail(
            f"Region {vbox} is not fully on a monitor - part "
            "of it sits in the gap between displays, where "
            "there are no pixels to capture, so it is "
            "refused rather than padded with invented pixels.",
            backend=name, region=vbox)
    contained = len(hit) == 1 and (
        int(hit[0]["x"]) <= vbox[0]
        and int(hit[0]["y"]) <= vbox[1]
        and vbox[2] <= int(hit[0]["x"]) + int(hit[0]["width"])
        and vbox[3] <= int(hit[0]["y"]) + int(hit[0]["height"]))
    if contained:
        out = hit[0]
        monitor = int(out["index"])
        region = (vbox[0] - int(out["x"]), vbox[1] - int(out["y"]),
                  vbox[2] - int(out["x"]), vbox[3] - int(out["y"]))
        try:
            raw = be.grab_frame(monitor, region)
        except CaptureFailed as e:
            if backend is None:  # D2: an engine error voids the cache
                invalidate_backend_cache()
            return _fail(e.detail, backend=name, monitor=monitor,
                         region=region)
        except Exception as e:  # noqa: BLE001
            if backend is None:  # D2: an engine error voids the cache
                invalidate_backend_cache()
            return _fail(
                f"Could not grab a frame: {type(e).__name__}: {e}",
                backend=name, monitor=monitor, region=region)
        arr, err = _check_frame(raw, "grab_virtual")
        if err:
            return _fail(err + " — no new frame was available",
                         backend=name, monitor=monitor, region=region)
        err = _check_frame_size(arr, region, "grab_virtual")
        if err:
            return _fail(err, backend=name, monitor=monitor,
                         region=region)
        blocked = _recheck_blocked(
            vbox, full_screen=bbox is None)
        if blocked is not None:
            return _fail(blocked, backend=name,
                         monitor=monitor, region=region)
        return _fresh_frame_dict(arr, now, monitor, region, name)
    # Multi-monitor rectangle: the platform backend serves it
    # on darwin (its own grab_virtual — the ImageGrab fallback
    # cannot tell a denied grab from a real one); elsewhere the
    # ImageGrab backend serves it, the only engine that natively
    # serves a multi-monitor rectangle.
    if name == "platform" or (
            backend is not None and name != "dxcam"
            and callable(getattr(be, "grab_virtual", None))):
        try:
            raw = be.grab_virtual(vbox)
        except CaptureFailed as e:
            return _fail(e.detail, backend=name, monitor=None,
                         region=vbox)
        except Exception as e:  # noqa: BLE001
            return _fail(
                f"Could not grab a frame: {type(e).__name__}: {e}",
                backend=name, monitor=None, region=vbox)
        arr, err = _check_frame(raw, "grab_virtual")
        if err:
            return _fail(err + " — no new frame was available",
                         backend=name, monitor=None, region=vbox)
        err = _check_frame_size(arr, vbox, "grab_virtual")
        if err:
            return _fail(err, backend=name, monitor=None,
                         region=vbox)
        blocked = _recheck_blocked(
            vbox, full_screen=bbox is None)
        if blocked is not None:
            return _fail(blocked, backend=name, monitor=None,
                         region=vbox)
        return _fresh_frame_dict(arr, now, None, vbox, name)
    if backend is not None and name != "dxcam":
        return _fail(
            "the selected capture backend cannot serve a "
            "multi-monitor region, so the capture is refused "
            "rather than grabbed through a different engine",
            backend=name, monitor=None, region=vbox)
    if name == "imagegrab":
        ig = be
    else:
        try:
            ig = _ImageGrabBackend()
            _imagegrab_module()  # Pillow present, or refuse honestly
        except _EngineUnavailable as e:
            return _fail(f"engine_unavailable: {e.detail}",
                         backend=name)
    try:
        raw = ig.grab_virtual(vbox)
    except CaptureFailed as e:
        return _fail(e.detail, backend="imagegrab", monitor=None,
                     region=vbox)
    except Exception as e:  # noqa: BLE001
        return _fail(f"Could not grab a frame: {type(e).__name__}: {e}",
                     backend="imagegrab", monitor=None, region=vbox)
    arr, err = _check_frame(raw, "grab_virtual")
    if err:
        return _fail(err + " — no new frame was available",
                     backend="imagegrab", monitor=None, region=vbox)
    err = _check_frame_size(arr, vbox, "grab_virtual")
    if err:
        return _fail(err, backend="imagegrab", monitor=None,
                     region=vbox)
    blocked = _recheck_blocked(vbox, full_screen=bbox is None)
    if blocked is not None:
        return _fail(blocked, backend="imagegrab", monitor=None,
                     region=vbox)
    return _fresh_frame_dict(arr, now, None, vbox, "imagegrab")


def virtual_screen_bounds(backend=None):
    """(left, top, right, bottom) of the whole virtual desktop,
    or None when it cannot be determined. Never raises — this
    is the one size probe; no caller grabs a full frame just
    to measure the screen any more."""
    try:
        be = _select_backend(backend)
        outputs = _outputs_or_error(be)
    except Exception:  # noqa: BLE001 — unmeasurable is None
        return None
    return _virtual_bounds(outputs)


# ----------------------------------------------------------------
# The bounded loop: start / latest / stop / collect
# ----------------------------------------------------------------

# One loop at a time per process (the DXcam camera is a
# single threaded capture; a second loop is a second camera
# on the same output). The state is the loop's, not a
# global capture — a driver that needs two loops says so
# with a second backend.
_LOOP = {"backend": None, "monitor": None, "region": None,
         "target_fps": None, "started_at": None}


def _loop_state() -> dict:
    return _LOOP


def start_capture(monitor: int = 1, region=None, target_fps: int = 30,
                  backend=None, clock=None) -> dict:
    """Start the threaded capture loop on one monitor (and
    region). ``monitor`` is the canonical index (1-based,
    primary-first); the default 1 IS the primary monitor.
    target_fps is 1..240 — outside it is refused,
    never silently slowed. Returns {"ok", "monitor", "region",
    "target_fps", "reason"}. A second start while one runs is
    refused (stop it first)."""
    now = _clock_or_real(clock)
    if _LOOP["backend"] is not None:
        try:
            _still_running = \
                _LOOP["backend"].is_loop_running() is not False
        except Exception:  # noqa: BLE001
            _still_running = True
        if _still_running:
            return {"ok": False, "monitor": _LOOP["monitor"],
                    "region": _LOOP["region"], "target_fps": None,
                    "reason": "a capture loop is already running — "
                              "stop it first"}
        _LOOP.update({"backend": None, "monitor": None,
                      "region": None, "target_fps": None,
                      "started_at": None,
                      "guard_checked_at": 0})
    parsed_fps = _whole_number(target_fps)
    if parsed_fps is None:
        return {"ok": False, "monitor": None, "region": None,
                "target_fps": None,
                "reason": "Target FPS must be a whole number "
                          f"(got {_short_repr(target_fps)})."}
    target_fps = parsed_fps
    if not MIN_TARGET_FPS <= target_fps <= MAX_TARGET_FPS:
        return {"ok": False, "monitor": None, "region": None,
                "target_fps": None,
                "reason": f"Target FPS must be between "
                          f"{MIN_TARGET_FPS} and {MAX_TARGET_FPS} "
                          f"(got {target_fps})."}
    try:
        be = _select_backend(backend)
        outputs = _outputs_or_error(be)
    except _EngineUnavailable as e:
        return {"ok": False, "monitor": None, "region": None,
                "target_fps": None,
                "reason": _clean_reason(
                    f"engine_unavailable: {e.detail}")}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "monitor": None, "region": None,
                "target_fps": None,
                "reason": _clean_reason(
                    f"Could not read the monitor list: {e}")}
    monitor, err = _validate_monitor(outputs, monitor)
    if err:
        return {"ok": False, "monitor": None, "region": None,
                "target_fps": None, "reason": err}
    region, err = _validate_region(outputs, monitor, region)
    if err:
        return {"ok": False, "monitor": monitor, "region": None,
                "target_fps": None, "reason": err}
    # Tier 5 B-H01: denylist + user exclusions before the loop
    # starts capturing (a loop would otherwise keep grabbing a
    # denylisted foreground until stopped). collect_frames funnels
    # through here, so it is gated too.
    out = next(o for o in outputs if o["index"] == monitor)
    vbox = (int(out["x"]) + region[0], int(out["y"]) + region[1],
            int(out["x"]) + region[2], int(out["y"]) + region[3])
    blocked = _capture_block_reason(vbox)
    if blocked is not None:
        return {"ok": False, "monitor": monitor, "region": region,
                "target_fps": None, "reason": blocked}
    started_at = _clock_stamp(now)
    if started_at is None:
        return {"ok": False, "monitor": monitor, "region": region,
                "target_fps": None,
                "reason": "the capture clock returned an "
                          "unreadable time, so the loop was "
                          "not started"}
    try:
        was_running = be.is_loop_running() is True
    except Exception:  # noqa: BLE001
        was_running = False
    try:
        be.start_loop(monitor, region, target_fps)
    except Exception as e:  # noqa: BLE001
        detail = e.detail if isinstance(e, CaptureFailed) \
            else f"{type(e).__name__}: {e}"
        if not was_running:
            try:
                be.stop_loop()
            except Exception:  # noqa: BLE001
                detail += ("; the half-started loop could not be "
                           "stopped cleanly either, so it stays "
                           "tracked - stop_capture can retry "
                           "stopping it")
                _LOOP.update({"backend": be, "monitor": monitor,
                              "region": region,
                              "target_fps": target_fps,
                              "started_at": started_at,
                              "guard_checked_at": 0})
        return {"ok": False, "monitor": monitor, "region": region,
                "target_fps": None,
                "reason": _clean_reason(
                    f"Could not start the capture loop: {detail}")
                if not isinstance(e, CaptureFailed)
                else _clean_reason(detail)}
    _LOOP.update({"backend": be, "monitor": monitor,
                  "region": region, "target_fps": target_fps,
                  "started_at": started_at,
                  "guard_checked_at": 0})
    return {"ok": True, "monitor": monitor, "region": region,
            "target_fps": target_fps, "reason": ""}


def latest_frame(backend=None, clock=None) -> dict:
    """The LATEST buffered frame from the running loop — with
    its own timestamp, labelled "latest-buffered". It is
    explicitly NOT a fresh grab: the caller asked for the
    latest, and the dict says so. Refuses honestly when no
    loop is running."""
    if backend is None:
        be = _LOOP["backend"]
        if be is None:
            return _fail("no capture loop is running — start one first")
    else:
        be = backend
        if _LOOP["backend"] is not be:
            return _fail("no capture loop is running on that backend — "
                         "start one first")
    monitor = _LOOP["monitor"]
    region = _LOOP["region"]
    guard_due = (
        time.monotonic() - float(_LOOP.get("guard_checked_at") or 0)
        >= 0.5)
    if guard_due and monitor is not None and region is not None:
        _LOOP["guard_checked_at"] = time.monotonic()
        try:
            outputs = _outputs_or_error(be)
        except Exception:
            stop_capture()
            return _fail(
                "the monitor list could not be read, so the "
                "capture loop was stopped instead of serving "
                "its last frame unchecked",
                backend=_backend_name(be),
                monitor=monitor, region=region)
        if not any(o["index"] == int(monitor) for o in outputs):
            stop_capture()
            return _fail(
                f"monitor {monitor} is no longer present - it "
                "may have been unplugged, so the capture loop "
                "was stopped instead of serving its last frame",
                backend=_backend_name(be),
                monitor=monitor, region=region)
        try:
            out = next(
                o for o in outputs if o["index"] == int(monitor))
            vbox = (int(out["x"]) + region[0],
                    int(out["y"]) + region[1],
                    int(out["x"]) + region[2],
                    int(out["y"]) + region[3])
        except Exception:
            out = None
            vbox = None
        if out is not None and (
                region[0] < 0 or region[1] < 0
                or region[2] > int(out["width"])
                or region[3] > int(out["height"])):
            stop_capture()
            return _fail(
                f"monitor {monitor} changed size, so the "
                "capture region no longer fits it and the "
                "capture loop was stopped instead of serving "
                "frames mapped to the old geometry",
                backend=_backend_name(be),
                monitor=monitor, region=region)
        blocked = _capture_block_reason(vbox)
        if blocked is not None:
            stop_capture()
            return _fail(blocked,
                         backend=_backend_name(be),
                         monitor=monitor, region=region)
    try:
        got = be.latest_loop_frame()
    except CaptureFailed as e:
        return _fail(e.detail)
    except Exception as e:  # noqa: BLE001
        return _fail(f"Could not read the latest frame: "
                     f"{type(e).__name__}: {e}")
    if got is None:
        return _fail("the capture loop has no frame buffered yet",
                     backend=_backend_name(be))
    try:
        frame, stamp = got
    except (TypeError, ValueError):
        return _fail("the capture loop returned an unreadable "
                     "buffered frame",
                     backend=_backend_name(be))
    stamp = _valid_stamp(stamp)
    if stamp is None:
        return _fail("the capture loop returned a frame with an "
                     "unreadable timestamp, so its freshness "
                     "cannot be trusted",
                     backend=_backend_name(be))
    started_at = _valid_stamp(_LOOP.get("started_at"),
                              allow_zero=True) or 0.0
    now_stamp = _clock_stamp(_clock_or_real(clock))
    if now_stamp is None:
        now_stamp = time.monotonic()
    if stamp > max(now_stamp, started_at) + 5.0:
        return _fail("the capture loop returned a frame stamped "
                     "in the future, so its freshness cannot "
                     "be trusted",
                     backend=_backend_name(be))
    if started_at and stamp < started_at - 1.0:
        return _fail("the capture loop returned a frame stamped "
                     "before this loop started, so it is not a "
                     "frame of the current capture",
                     backend=_backend_name(be))
    if now_stamp - stamp > 30.0:
        return _fail("the capture loop's latest frame is over "
                     "30 seconds old, so it is refused rather "
                     "than served as the current screen",
                     backend=_backend_name(be))
    arr, err = _check_frame(frame, "latest_frame")
    if err:
        return _fail(err,
                     backend=_backend_name(be))
    if _LOOP["region"] is not None:
        err = _check_frame_size(arr, _LOOP["region"],
                                "latest_frame")
        if err:
            return _fail(
                err, backend=_backend_name(be),
                monitor=_LOOP["monitor"], region=_LOOP["region"])
    return _frame_dict(arr, stamp, _LOOP["monitor"],
                       _LOOP["region"], "latest-buffered",
                       _backend_name(be))


def stop_capture(backend=None) -> dict:
    """Stop the running loop (and release its camera).
    Returns {"ok", "reason"}; stopping when nothing runs is
    ok True with a note, never an error. A backend that is
    not the running loop's is never stopped, and the loop
    state is cleared only for the loop that was stopped."""
    if backend is None:
        be = _LOOP["backend"]
        if be is None:
            return {"ok": True, "reason": "no capture loop was running"}
    else:
        be = backend
        if _LOOP["backend"] is not be:
            return {"ok": True,
                    "reason": "no capture loop was running on that "
                              "backend"}
    try:
        be.stop_loop()
    except Exception as e:  # noqa: BLE001
        return {"ok": False,
                "reason": _clean_reason(
                    "Could not stop the capture loop cleanly, "
                    "so it stays tracked and stopping can be "
                    f"retried: {e}")}
    _LOOP.update({"backend": None, "monitor": None, "region": None,
                  "target_fps": None, "started_at": None,
                  "guard_checked_at": 0})
    return {"ok": True, "reason": ""}


def collect_frames(monitor: int = 1, region=None, duration_s: float = 1.0,
                   target_fps: int = 30, max_frames: int = 100,
                   backend=None, clock=None) -> dict:
    """A BOUNDED synchronous collection on one monitor (canonical
    index, 1-based; default 1 is the primary monitor): run the loop for at
    most ``duration_s`` seconds at ``target_fps`` frames per
    second, collecting at most ``max_frames`` frames, then
    stop. Returns {"ok", "frames": [frame dicts], "count",
    "duration_s", "reason"}. The bounds are the design: a
    collection cannot run forever and cannot eat the machine
    — duration is 0.1..3600 s, target_fps 1..240, max_frames
    1..10000, all refused outside their range, never clamped."""
    now = _clock_or_real(clock)
    if isinstance(duration_s, bool) \
            or not isinstance(duration_s, (int, float)) \
            or duration_s != duration_s \
            or duration_s in (float("inf"), float("-inf")):
        return {"ok": False, "frames": [], "count": 0,
                "duration_s": 0.0,
                "reason": f"duration_s must be a number "
                          f"(got {_short_repr(duration_s)})."}
    if not 0.1 <= duration_s <= MAX_COLLECT_SECONDS:
        return {"ok": False, "frames": [], "count": 0,
                "duration_s": 0.0,
                "reason": f"duration_s must be between 0.1 and "
                          f"{MAX_COLLECT_SECONDS} (got {_short_repr(duration_s)})."}
    for name, value, lo, hi in (
            ("target_fps", target_fps, MIN_TARGET_FPS, MAX_TARGET_FPS),
            ("max_frames", max_frames, 1, MAX_COLLECT_FRAMES)):
        parsed = _whole_number(value)
        if parsed is None:
            return {"ok": False, "frames": [], "count": 0,
                    "duration_s": 0.0,
                    "reason": f"{name} must be a whole number "
                              f"(got {_short_repr(value)})."}
        if not lo <= parsed <= hi:
            return {"ok": False, "frames": [], "count": 0,
                    "duration_s": 0.0,
                    "reason": f"{name} must be between {lo} and "
                              f"{hi} (got {_short_repr(value)})."}
        if name == "target_fps":
            target_fps = parsed
        else:
            max_frames = parsed
    started = start_capture(monitor=monitor, region=region,
                            target_fps=int(target_fps),
                            backend=backend, clock=clock)
    if not started["ok"]:
        return {"ok": False, "frames": [], "count": 0,
                "duration_s": 0.0, "reason": started["reason"]}
    frames = []
    last_failure = ""
    # Tier 5 B-L02: the ImageGrab loop backend serves the same
    # buffered frame for ~3 polls (a GDI grab takes ~100 ms), so
    # append a frame only when its timestamp is NEWER than the
    # last appended frame's — duplicate buffered frames no longer
    # inflate `count`.
    last_ts = None
    begin = _clock_stamp(now)
    if begin is None:
        stop_capture()
        return {"ok": False, "frames": [], "count": 0,
                "duration_s": 0.0,
                "reason": "the capture clock returned an "
                          "unreadable time, so the collection "
                          "was stopped"}
    polls = 0
    max_polls = int(float(duration_s) * int(target_fps)) + 1000
    try:
        while (len(frames) < int(max_frames)
               and polls <= max_polls
               and (_clock_stamp(now) or begin) - begin
               < float(duration_s)):
            polls += 1
            got = latest_frame(clock=clock)
            if got["ok"]:
                ts = got.get("timestamp")
                if last_ts is None or (ts is not None and ts > last_ts):
                    frames.append(got)
                    last_ts = ts
            elif got.get("reason"):
                last_failure = str(got["reason"])
                if "no capture loop is running" in last_failure \
                        or "capture refused" in last_failure:
                    break
            now.sleep(1.0 / int(target_fps))
    finally:
        _stopped = stop_capture()
        if not _stopped["ok"]:
            last_failure = (
                f"{last_failure}; {_stopped['reason']}"
                if last_failure else _stopped["reason"])
    end = _clock_stamp(now)
    elapsed = max(0.0, end - begin) if end is not None else 0.0
    if not frames:
        return {"ok": False, "frames": [], "count": 0,
                "duration_s": elapsed,
                "reason": last_failure or
                "the capture loop produced no frames"}
    return {"ok": True, "frames": frames, "count": len(frames),
            "duration_s": elapsed, "reason": last_failure}
