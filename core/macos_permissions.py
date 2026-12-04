"""macOS TCC permission inventory (Mac Phase 1, 2026-12-04).

The first-launch grants VYUK needs on macOS, and each one's current
state — observed, never requested. Requesting a grant (the system
prompt) comes in Phase 3/6; this module only reads, using the
system's no-prompt preflight probes where one exists.

States are 'granted' / 'denied' / 'unknown' — never guessed. On
non-macOS every grant is 'unknown (not macOS)'. No new dependencies:
pyobjc is approved for Phase 3, not Phase 1, so the darwin probes go
through lazy stdlib ctypes against the system frameworks.

Probes (all no-prompt by API contract — the prompting variants are
named here only so a later reader can see they were deliberately
NOT used):
  * Accessibility — AXIsProcessTrusted() (ApplicationServices).
    The WithOptions variant can prompt; this module never calls it.
  * Screen Recording — CGPreflightScreenCaptureAccess()
    (CoreGraphics, macOS 10.15+). The CGRequest... variant prompts;
    never called here.
  * Microphone — NO no-prompt probe exists via plain ctypes. The
    only public API is AVFoundation's
    +[AVCaptureDevice authorizationStatusForMediaType:], an
    Objective-C class method that needs the ObjC runtime (pyobjc,
    Phase 3). Until then the microphone honestly reports
    'unknown' with that reason — never faked.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import sys

# (key, label, TCC service, why VYUK needs it)
PERMISSIONS = (
    ("accessibility", "Accessibility", "kTCCServiceAccessibility",
     "drives the keyboard, mouse and windows by voice"),
    ("screen_recording", "Screen Recording", "kTCCServiceScreenCapture",
     "reads the screen to answer questions about it and click what you name"),
    ("microphone", "Microphone", "kTCCServiceMicrophone",
     "hears spoken commands"),
)

# key -> (framework path, find_library fallback, no-prompt probe name)
_PROBES = {
    "accessibility": (
        "/System/Library/Frameworks/ApplicationServices.framework"
        "/ApplicationServices",
        "ApplicationServices",
        "AXIsProcessTrusted",
    ),
    "screen_recording": (
        "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics",
        "CoreGraphics",
        "CGPreflightScreenCaptureAccess",
    ),
    # Microphone deliberately has no entry: there is no no-prompt
    # probe for it via plain ctypes (see the module docstring).
}

_FUNC_CACHE: dict[str, object] = {}


def _effective_platform(platform=None):
    return platform if platform is not None else sys.platform


def _load_probe(key):
    """The no-prompt probe function for `key`, or (None, reason).

    Tries the explicit framework path first, then
    ctypes.util.find_library as a fallback. Never raises; a
    framework that cannot load on this machine is reported, not
    treated as a denial."""
    if key in _FUNC_CACHE:
        return _FUNC_CACHE[key]
    path, fallback_lib, func_name = _PROBES[key]
    lib = None
    error = ""
    for candidate in (path, ctypes.util.find_library(fallback_lib)):
        if not candidate:
            continue
        try:
            lib = ctypes.CDLL(candidate)
            break
        except Exception as exc:  # noqa: BLE001 — a missing framework is a verdict input
            error = f"{type(exc).__name__}: {exc}"
    if lib is None:
        result = (None, f"probe unavailable — the {fallback_lib} "
                        f"framework could not be loaded"
                        + (f" ({error})" if error else ""))
        _FUNC_CACHE[key] = result
        return result
    try:
        func = getattr(lib, func_name)
    except Exception as exc:  # noqa: BLE001 — a missing symbol is a verdict input
        result = (None, f"probe unavailable — {func_name} is not "
                        f"in {fallback_lib} ({type(exc).__name__})")
        _FUNC_CACHE[key] = result
        return result
    func.restype = ctypes.c_bool
    func.argtypes = []
    result = (func, "")
    _FUNC_CACHE[key] = result
    return result


def _probe_bool(key):
    """Run a no-prompt boolean probe. Returns (state, detail)."""
    try:
        func, reason = _load_probe(key)
    except Exception as exc:  # noqa: BLE001 — a failing loader is unknown, never a denial
        return "unknown", (f"probe failed — {type(exc).__name__}: "
                           f"{exc}")
    if func is None:
        return "unknown", reason
    try:
        granted = bool(func())
    except Exception as exc:  # noqa: BLE001 — a failing probe is unknown, never a denial
        return "unknown", (f"probe failed — {type(exc).__name__}: "
                           f"{exc}")
    if granted:
        return "granted", "granted — the system reports this TCC grant as on"
    return "denied", ("not granted — VYUK will ask for this grant "
                      "on first use")


def permission_inventory(platform=None):
    """The TCC grants VYUK needs and each one's current state.

    Returns a list of dicts with keys: key, label, service, why,
    state ('granted' / 'denied' / 'unknown'), detail (one line).
    Never raises, never prompts, never requests a grant. On
    non-macOS every grant is 'unknown' with the reason 'not
    macOS'. `platform` is a test seam (None = sys.platform)."""
    plat = _effective_platform(platform)
    items = []
    for key, label, service, why in PERMISSIONS:
        if plat != "darwin":
            items.append({
                "key": key, "label": label, "service": service,
                "why": why, "state": "unknown",
                "detail": "unknown — not macOS; TCC grants exist "
                          "only on macOS",
            })
            continue
        if key == "microphone":
            # No no-prompt probe via plain ctypes (see the module
            # docstring): report unknown and say why, never fake it.
            items.append({
                "key": key, "label": label, "service": service,
                "why": why, "state": "unknown",
                "detail": "unknown — no no-prompt probe exists via "
                          "plain ctypes; the only public API is "
                          "AVFoundation's "
                          "authorizationStatusForMediaType, an "
                          "Objective-C method that needs pyobjc "
                          "(Phase 3); VYUK asks on first use instead",
            })
            continue
        state, detail = _probe_bool(key)
        items.append({
            "key": key, "label": label, "service": service,
            "why": why, "state": state, "detail": detail,
        })
    return items
