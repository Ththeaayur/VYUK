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
    Phase 3). Phase 3d adds that path (``_probe_microphone_pyobjc``):
    the AVFoundation module is imported lazily, the status enum
    maps authorized→granted, denied/restricted→denied, not
    determined→unknown ("not yet asked"); when AVFoundation cannot
    be reached the microphone honestly keeps the Phase 1 'unknown'
    and its reason — never faked. The prompting request-access
    variant PROMPTS, so it is never called here; requesting
    belongs to Phase 6.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import importlib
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


# Mac Phase 3d — the microphone probe via AVFoundation (pyobjc).
#
# AVAuthorizationStatus values (AVFoundation/AVCaptureDevice.h):
# NotDetermined = 0, Restricted = 1, Denied = 2, Authorized = 3.
_AV_AUTHORIZATION_NOT_DETERMINED = 0
_AV_AUTHORIZATION_RESTRICTED = 1
_AV_AUTHORIZATION_DENIED = 2
_AV_AUTHORIZATION_AUTHORIZED = 3

# The exact "not yet asked" detail, kept in one place so the
# inventory row and any later caller agree.
_MIC_NOT_YET_ASKED_DETAIL = (
    "unknown — not yet asked; macOS has not prompted for the "
    "microphone yet, so VYUK asks on first use")


def _probe_microphone_pyobjc():
    """(state, detail) for the microphone via AVFoundation's
    +[AVCaptureDevice authorizationStatusForMediaType:], or None
    when AVFoundation cannot be reached (the caller then keeps
    the existing ctypes-era unknown). Never raises, never
    prompts: the prompting request-access variant is never
    called — requesting belongs to Phase 6. The module is
    imported lazily (``importlib`` consults ``sys.modules``, so
    tests inject a fake AVFoundation there); nothing is cached,
    so a removed fake stops being used."""
    try:
        avf = importlib.import_module("AVFoundation")
    except Exception:  # noqa: BLE001 — no pyobjc AVFoundation is a verdict input
        return None
    cls = getattr(avf, "AVCaptureDevice", None)
    if cls is None:
        return None
    fn = getattr(cls, "authorizationStatusForMediaType_", None)
    if fn is None:
        return None
    media_type = getattr(avf, "AVMediaTypeAudio", "soun")
    try:
        status = int(fn(media_type))
    except Exception as exc:  # noqa: BLE001 — a failing probe is unknown, never a denial
        return "unknown", (f"probe failed — {type(exc).__name__}: "
                           f"{exc}")
    if status == _AV_AUTHORIZATION_AUTHORIZED:
        return "granted", ("granted — the system reports this TCC "
                           "grant as on")
    if status == _AV_AUTHORIZATION_DENIED:
        return "denied", ("not granted — VYUK will ask for this grant "
                          "on first use")
    if status == _AV_AUTHORIZATION_RESTRICTED:
        return "denied", ("restricted — the system restricts "
                          "microphone access (for example, parental "
                          "controls or device management), so VYUK "
                          "cannot ask for it")
    if status == _AV_AUTHORIZATION_NOT_DETERMINED:
        return "unknown", _MIC_NOT_YET_ASKED_DETAIL
    return "unknown", (f"unknown — AVFoundation reported an "
                       f"unrecognised authorisation status ({status})")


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
            # Phase 3d: the pyobjc probe (AVFoundation) when it can
            # be reached; otherwise the Phase 1 unknown and its
            # reason, unchanged — never faked.
            probed = _probe_microphone_pyobjc()
            if probed is not None:
                state, detail = probed
            else:
                state, detail = (
                    "unknown",
                    "unknown — no no-prompt probe exists via "
                    "plain ctypes; the only public API is "
                    "AVFoundation's "
                    "authorizationStatusForMediaType, an "
                    "Objective-C method that needs pyobjc "
                    "(Phase 3); VYUK asks on first use instead")
            items.append({
                "key": key, "label": label, "service": service,
                "why": why, "state": state, "detail": detail,
            })
            continue
        state, detail = _probe_bool(key)
        items.append({
            "key": key, "label": label, "service": service,
            "why": why, "state": state, "detail": detail,
        })
    return items


# Mac Phase 2 — the microphone-denied sentence, in one place.
#
# The plan requires a denied mic to refuse with the EXACT Settings
# path on macOS ("System Settings → Privacy & Security →
# Microphone → VYUK"). The in-app grants store already refuses
# input; what it never named is where to fix it — and the GUI's
# OS-denied hint was Windows-only ("Windows has the microphone
# off for desktop apps…"). Both call sites (capture_guard's mic
# refusal, the GUI deaf-watch hint) read this helper so the
# sentence cannot drift between them. Non-macOS returns None
# and callers keep their existing wording — Windows text is
# byte-identical.
_MIC_DENIED_HINT_DARWIN = (
    "macOS has the microphone off for VYUK, so nothing you say "
    "is heard — open System Settings → Privacy & Security → "
    "Microphone and turn on VYUK.")

# PortAudio / sounddevice wordings that mean the OS refused the
# mic (permission), as opposed to a busy/unplugged/wrong device.
# Matched case-insensitively against the open error.
_MIC_PERMISSION_MARKERS = (
    "permission",
    "denied",
    "not permitted",
    "not authorised",
    "not authorized",
    "restricted",
)


def mic_denied_hint(platform=None) -> str | None:
    """The microphone-denied sentence for `platform`, or None
    when the platform has no Mac-specific sentence (callers keep
    their existing wording). `platform` is a test seam (None =
    sys.platform), following permission_inventory()."""
    plat = _effective_platform(platform)
    if plat != "darwin":
        return None
    return _MIC_DENIED_HINT_DARWIN


# Mac Phase 3a — the screen-recording-denied sentence, in one place,
# mirroring the microphone one above: the grab refuses with the
# EXACT Settings path ("System Settings → Privacy & Security →
# Screen Recording → VYUK"), because a denied grant yields a
# wallpaper-only frame on modern macOS and the user must know
# where to fix it. Non-macOS returns None and callers keep their
# existing wording.
_SCREEN_RECORDING_DENIED_HINT_DARWIN = (
    "macOS has Screen Recording off for VYUK, so the screen "
    "cannot be read — open System Settings → Privacy & Security → "
    "Screen Recording and turn on VYUK.")


def screen_recording_denied_hint(platform=None) -> str | None:
    """The screen-recording-denied sentence for `platform`, or
    None when the platform has no Mac-specific sentence (callers
    keep their existing wording). `platform` is a test seam (None
    = sys.platform), following mic_denied_hint()."""
    plat = _effective_platform(platform)
    if plat != "darwin":
        return None
    return _SCREEN_RECORDING_DENIED_HINT_DARWIN


# Mac Phase 3b — the accessibility-denied sentence, in one place,
# mirroring the microphone/screen-recording ones above: AX window
# control (focus/minimise/maximise/close) is silently dropped by
# the OS without the Accessibility grant, so the refusal names
# the EXACT Settings path ("System Settings → Privacy & Security →
# Accessibility → VYUK"). Non-macOS returns None and callers keep
# their existing wording.
_ACCESSIBILITY_DENIED_HINT_DARWIN = (
    "macOS has Accessibility off for VYUK, so window control "
    "cannot be delivered — open System Settings → Privacy & "
    "Security → Accessibility and turn on VYUK.")


def accessibility_denied_hint(platform=None) -> str | None:
    """The accessibility-denied sentence for `platform`, or None
    when the platform has no Mac-specific sentence (callers keep
    their existing wording). `platform` is a test seam (None =
    sys.platform), following mic_denied_hint()."""
    plat = _effective_platform(platform)
    if plat != "darwin":
        return None
    return _ACCESSIBILITY_DENIED_HINT_DARWIN


def mic_error_is_permission_denial(error) -> bool:
    """True when a mic open error reads like an OS permission
    denial rather than a busy/unplugged/wrong device. Never
    raises; a non-string error is not a denial."""
    try:
        text = str(error or "").strip().lower()
    except Exception:  # noqa: BLE001 — an unreadable error is not a denial
        return False
    if not text:
        return False
    return any(marker in text for marker in _MIC_PERMISSION_MARKERS)
