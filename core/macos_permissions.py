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


# Mac Phase 6 Group B — the input-monitoring-denied sentence, in
# one place, mirroring the accessibility one above: a CGEventTap
# that listens for key events needs the Input Monitoring grant
# (in addition to Accessibility trust), so a tap that macOS
# refuses names the EXACT Settings path ("System Settings →
# Privacy & Security → Input Monitoring → VYUK"). Non-macOS
# returns None and callers keep their existing wording.
_INPUT_MONITORING_DENIED_HINT_DARWIN = (
    "macOS has Input Monitoring off for VYUK, so global hotkeys "
    "cannot be heard — open System Settings → Privacy & Security → "
    "Input Monitoring and turn on VYUK.")


def input_monitoring_denied_hint(platform=None) -> str | None:
    """The input-monitoring-denied sentence for `platform`, or
    None when the platform has no Mac-specific sentence (callers
    keep their existing wording). `platform` is a test seam (None
    = sys.platform), following accessibility_denied_hint()."""
    plat = _effective_platform(platform)
    if plat != "darwin":
        return None
    return _INPUT_MONITORING_DENIED_HINT_DARWIN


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


# ------------------------------------------------------------------
# Mac Phase 6 (Group C) — TCC permission onboarding flow.
#
# The Phase 1/3 inventory only READS grants; this section REQUESTS
# them, at first use of the feature that needs one, never at
# startup, never twice for the same grant in one session. The
# rules, in order:
#
#   1. The grant is requested only when a feature first needs it
#      (``ensure_permission`` is the gate call sites use).
#   2. A denied grant is REMEMBERED in DATA_DIR
#      (``mac_permission_denials.json``) — the feature explains
#      itself afterwards instead of re-prompting on every turn.
#   3. A grant revoked mid-session degrades at the NEXT call:
#      every gate re-probes the live state, never a cached one.
#   4. The gate only ever refuses when the grant is KNOWN denied
#      (the live probe says denied and the denial is remembered
#      or was just answered at the prompt). When the prompt
#      machinery cannot ask, or the answer has not settled, the
#      gate lets the call through — the feature's own probe (the
#      Phase 3 grab / input / mic-open refusal) is the backstop
#      and still refuses honestly. A broken flow must never be
#      the thing that breaks voice, clicks or vision.
#   5. Every refusal names the exact Settings pane in text, and
#      ``open_settings_pane`` deep-links to it
#      (``x-apple.systempreferences:``); the text is the contract,
#      the link is a convenience.
#
# The prompting variants used here are the ones the Phase 1
# docstring deliberately did NOT call:
#   * Accessibility — AXIsProcessTrustedWithOptions(prompt=True)
#     via lazy ctypes (no pyobjc needed).
#   * Screen Recording — CGRequestScreenCaptureAccess() via lazy
#     ctypes.
#   * Microphone — AVFoundation
#     +[AVCaptureDevice requestAccessForMediaType:completionHandler:]
#     via lazy pyobjc; without pyobjc there is no programmatic
#     prompt, so the gate lets the mic open trigger it natively
#     (opening the mic IS the prompt on macOS) after explaining
#     first. Never faked, never forced.
#
# All platform imports stay lazy/guarded: importing this module
# works headless with no Mac libraries. Every public function
# here takes ``platform`` as a test seam (None = sys.platform)
# and never raises.

import json
import subprocess

try:
    from . import store_base
except ImportError:
    import importlib.util as _ilu
    from pathlib import Path as _Path
    _spec = _ilu.spec_from_file_location(
        "store_base", _Path(__file__).with_name("store_base.py"))
    store_base = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(store_base)
import threading
from datetime import datetime, timezone
from pathlib import Path

_PERMISSION_KEYS = tuple(key for key, _, _, _ in PERMISSIONS)

# key -> (pane label, Settings path text, deep-link URL)
_SETTINGS_PANES = {
    "accessibility": (
        "Accessibility",
        "System Settings → Privacy & Security → Accessibility",
        "x-apple.systempreferences:com.apple.preference.security"
        "?Privacy_Accessibility",
    ),
    "screen_recording": (
        "Screen Recording",
        "System Settings → Privacy & Security → Screen Recording",
        "x-apple.systempreferences:com.apple.preference.security"
        "?Privacy_ScreenCapture",
    ),
    "microphone": (
        "Microphone",
        "System Settings → Privacy & Security → Microphone",
        "x-apple.systempreferences:com.apple.preference.security"
        "?Privacy_Microphone",
    ),
    "camera": (
        "Camera",
        "System Settings → Privacy & Security → Camera",
        "x-apple.systempreferences:com.apple.preference.security"
        "?Privacy_Camera",
    ),
}

_DENIALS_FILENAME = "mac_permission_denials.json"

# Grants prompted for in this process (rule 1/2: never twice in
# one session). Only set when the prompt was actually attempted;
# a grant whose prompt machinery is unavailable is not marked,
# so a later call with working machinery can still ask.
_PROMPTED_THIS_SESSION: set[str] = set()

# Microphone prompt wait: the system dialog is answered by a
# human, so the wait is bounded — an unanswered dialog degrades
# to "not settled" and the mic open is the backstop.
_MIC_PROMPT_TIMEOUT_S = 15.0


def reset_session_prompts() -> None:
    """Forget which grants were prompted for in this process.

    Tests only (and a future explicit "ask me again" action):
    production code never calls it — the session-once rule is
    the point."""
    _PROMPTED_THIS_SESSION.clear()


def settings_pane(key):
    """(label, Settings-path text, deep-link URL) for `key`, or
    None for an unknown permission. The text is the contract;
    the URL is a convenience."""
    return _SETTINGS_PANES.get(key)


def settings_pane_url(key):
    """The ``x-apple.systempreferences:`` deep link for `key`'s
    pane, or None for an unknown permission."""
    pane = _SETTINGS_PANES.get(key)
    return pane[2] if pane else None


def _default_opener(url):
    """Open a URL with the macOS ``open`` command. Returns True
    when ``open`` exits 0. Never raises."""
    try:
        done = subprocess.run(
            ["open", url], timeout=15,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            check=False)
        return done.returncode == 0
    except Exception:  # noqa: BLE001 — an unopenable pane is a verdict
        return False


def open_settings_pane(key, platform=None, opener=None):
    """Open the System Settings pane for `key`. Returns
    (ok, message). Off macOS, or for an unknown permission, a
    refusal — never a guess, never an exception. `opener` is a
    test seam (a callable taking the URL and returning bool)."""
    pane = _SETTINGS_PANES.get(key)
    if pane is None:
        return False, f"unknown macOS permission {key!r} — no Settings pane for it"
    label, path_text, url = pane
    if _effective_platform(platform) != "darwin":
        return False, ("Settings panes exist only on macOS — on this "
                       f"machine, turn on {label} in the OS settings "
                       "instead")
    run = opener or _default_opener
    try:
        opened = bool(run(url))
    except Exception as exc:  # noqa: BLE001 — an opener fault is a refusal
        return False, (f"could not open {path_text} "
                       f"({type(exc).__name__}: {exc}) — open it by hand")
    if opened:
        return True, f"opened {path_text} — turn on VYUK there"
    return False, (f"could not open {path_text} — open it by hand: "
                   f"{path_text}")


def _resolve_data_dir():
    """DATA_DIR for the denial record: core.config's, resolved
    lazily so importing this module stays stdlib-only. Falls
    back to the Mac app-data path (or a tree-relative data/)
    when config cannot be imported."""
    try:
        from .config import DATA_DIR as _dir
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.config import DATA_DIR as _dir
        except Exception:  # noqa: BLE001 — config unreachable
            if sys.platform == "darwin":
                _dir = (Path.home() / "Library" / "Application Support"
                        / "VYUK" / "data")
            else:
                _dir = Path("data")
    return Path(_dir)


def _denial_record_path(data_dir=None):
    base = Path(data_dir) if data_dir is not None else _resolve_data_dir()
    return base / _DENIALS_FILENAME


def load_denials(data_dir=None):
    """The remembered denials: {key: {denied_at, feature, count}}.
    A missing or corrupt record reads as empty — a broken file
    must never block a feature. Never raises."""
    path = _denial_record_path(data_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing/corrupt is empty
        return {}
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items()
            if k in _PERMISSION_KEYS and isinstance(v, dict)}


def record_denial(key, feature="", data_dir=None):
    """Remember that `key` was denied (first-use prompt answered
    no, or the live probe says denied). Returns the stored entry
    (or {} when the record could not be written — the denial is
    still honoured this session via _PROMPTED_THIS_SESSION).
    Never raises."""
    if key not in _PERMISSION_KEYS:
        return {}
    denials = load_denials(data_dir)
    entry = dict(denials.get(key) or {})
    entry["denied_at"] = datetime.now(timezone.utc).isoformat()
    entry["feature"] = str(feature or entry.get("feature") or "")
    try:
        entry["count"] = int(entry.get("count") or 0) + 1
    except Exception:  # noqa: BLE001 — a corrupt count restarts at 1
        entry["count"] = 1
    denials[key] = entry
    try:
        path = _denial_record_path(data_dir)
        store_base.save_json_store(
            path, denials, expect=dict, indent=2, sort_keys=True)
    except Exception:  # noqa: BLE001 — persistence is best-effort
        pass
    return entry


def clear_denial(key, data_dir=None):
    """Forget a remembered denial — called when the live probe
    says the grant is on again (the user turned it on in
    Settings). Never raises."""
    if key not in _PERMISSION_KEYS:
        return
    denials = load_denials(data_dir)
    if key not in denials:
        return
    del denials[key]
    try:
        path = _denial_record_path(data_dir)
        store_base.save_json_store(
            path, denials, expect=dict, indent=2, sort_keys=True)
    except Exception:  # noqa: BLE001 — persistence is best-effort
        pass


def _why_for(key):
    for k, _label, _service, why in PERMISSIONS:
        if k == key:
            return why
    return ""


def explain_permission(key, feature=""):
    """The plain-words first-use explanation for `key`: why VYUK
    needs it, what macOS will ask, and where to change it later.
    No prompt is shown and nothing is recorded — this is the
    text the caller shows BEFORE the system prompt appears."""
    pane = _SETTINGS_PANES.get(key)
    if pane is None:
        return f"unknown macOS permission {key!r}"
    label, path_text, url = pane
    doing = str(feature or _why_for(key)).strip() or "work"
    return (f"VYUK needs {label} to {doing}. macOS blocks apps "
            f"from doing that until you allow it, so it will ask "
            f"once — click Allow. You can change it later in "
            f"{path_text} → VYUK. (Open the pane: {url})")


def denied_explanation(key, feature=""):
    """The refusal for a remembered/known denial: what cannot
    happen, the exact Settings path, and the promise that VYUK
    will not ask again until the user turns it on there."""
    pane = _SETTINGS_PANES.get(key)
    if pane is None:
        return f"unknown macOS permission {key!r}"
    label, path_text, _url = pane
    doing = str(feature or _why_for(key)).strip() or "work"
    return (f"macOS has {label} off for VYUK, so VYUK cannot "
            f"{doing} — open {path_text} and turn on VYUK. VYUK "
            f"will not ask again until you turn it on there.")


def _probe_state(key, platform, probe):
    """The live state for `key` ('granted' / 'denied' /
    'unknown'). `probe` is a test seam: a callable taking the
    key and returning a state string, or a dict mapping keys to
    states. Without it, the Phase 1/3 inventory is the probe —
    it re-reads the live state on every call, so a grant
    revoked mid-session is seen at the next gate."""
    if callable(probe):
        try:
            state = str(probe(key)).strip().lower()
        except Exception:  # noqa: BLE001 — a broken probe is unknown
            return "unknown"
        return state if state in ("granted", "denied", "unknown") else "unknown"
    if isinstance(probe, dict):
        state = str(probe.get(key, "unknown")).strip().lower()
        return state if state in ("granted", "denied", "unknown") else "unknown"
    try:
        for item in permission_inventory(platform):
            if item["key"] == key:
                return item["state"]
    except Exception:  # noqa: BLE001 — a broken inventory is unknown
        return "unknown"
    return "unknown"


# -- the prompting variants (Phase 6; see the section header) ------

def _request_accessibility_ctypes():
    """Trigger the Accessibility prompt via
    AXIsProcessTrustedWithOptions(prompt=True). Returns
    (granted: bool | None, detail). None means the prompt could
    not be shown at all — the caller must not treat that as a
    denial. Never raises."""
    try:
        app_services = ctypes.CDLL(
            "/System/Library/Frameworks/ApplicationServices.framework"
            "/ApplicationServices")
        core_foundation = ctypes.CDLL(
            "/System/Library/Frameworks/CoreFoundation.framework"
            "/CoreFoundation")
    except Exception as exc:  # noqa: BLE001 — no Mac frameworks
        return None, (f"could not load the Accessibility framework "
                      f"({type(exc).__name__}: {exc})")
    key_ref = options_ref = None
    try:
        cf = core_foundation
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        # kCFStringEncodingUTF8 == 0x08000100.
        key_ref = cf.CFStringCreateWithCString(
            None, b"AXTrustedCheckOptionPrompt", 0x08000100)
        if not key_ref:
            return None, "could not build the prompt option"
        cf.CFDictionaryCreate.restype = ctypes.c_void_p
        cf.CFDictionaryCreate.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_long,
            ctypes.c_void_p, ctypes.c_void_p]
        key_cb = ctypes.c_void_p.in_dll(
            cf, "kCFTypeDictionaryKeyCallBacks")
        value_cb = ctypes.c_void_p.in_dll(
            cf, "kCFTypeDictionaryValueCallBacks")
        true_ref = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
        keys = (ctypes.c_void_p * 1)(key_ref)
        values = (ctypes.c_void_p * 1)(true_ref.value)
        options_ref = cf.CFDictionaryCreate(
            None, keys, values, 1, key_cb, value_cb)
        if not options_ref:
            return None, "could not build the prompt options"
        app_services.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
        app_services.AXIsProcessTrustedWithOptions.argtypes = [
            ctypes.c_void_p]
        trusted = bool(
            app_services.AXIsProcessTrustedWithOptions(options_ref))
        return trusted, ("granted — macOS reports Accessibility as "
                         "on" if trusted else
                         "not granted after the prompt")
    except Exception as exc:  # noqa: BLE001 — a failed prompt is not a denial
        return None, (f"the Accessibility prompt could not be shown "
                      f"({type(exc).__name__}: {exc})")
    finally:
        try:
            cf = core_foundation
            cf.CFRelease.restype = None
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            if options_ref:
                cf.CFRelease(options_ref)
            if key_ref:
                cf.CFRelease(key_ref)
        except Exception:  # noqa: BLE001 — release is best-effort
            pass


def _request_screen_recording_ctypes():
    """Trigger the Screen Recording prompt via
    CGRequestScreenCaptureAccess(). Returns (granted: bool |
    None, detail). None means the prompt could not be shown —
    never a denial. Never raises."""
    try:
        lib = ctypes.CDLL(
            "/System/Library/Frameworks/CoreGraphics.framework"
            "/CoreGraphics")
    except Exception as exc:  # noqa: BLE001 — no Mac frameworks
        return None, (f"could not load CoreGraphics "
                      f"({type(exc).__name__}: {exc})")
    try:
        fn = lib.CGRequestScreenCaptureAccess
    except Exception:  # noqa: BLE001 — a missing symbol is not a denial
        return None, ("CGRequestScreenCaptureAccess is not in "
                      "CoreGraphics on this macOS version")
    fn.restype = ctypes.c_bool
    fn.argtypes = []
    try:
        granted = bool(fn())
    except Exception as exc:  # noqa: BLE001 — a failed prompt is not a denial
        return None, (f"the Screen Recording prompt could not be "
                      f"shown ({type(exc).__name__}: {exc})")
    return granted, ("granted — macOS reports Screen Recording as "
                     "on" if granted else "not granted after the prompt")


def _request_microphone_pyobjc(timeout=_MIC_PROMPT_TIMEOUT_S):
    """Trigger the Microphone prompt via AVFoundation
    requestAccessForMediaType:completionHandler:. Returns
    (granted: bool | None, detail). None means the prompt could
    not be shown (no pyobjc/AVFoundation — the mic open is then
    the prompt, see the section header) or is still open when
    the bounded wait ends — never a denial. Never raises."""
    try:
        avf = importlib.import_module("AVFoundation")
    except Exception:  # noqa: BLE001 — no pyobjc AVFoundation
        return None, ("AVFoundation (pyobjc) is not available, so "
                      "VYUK cannot show the microphone prompt itself "
                      "— the prompt appears when the microphone "
                      "first opens")
    cls = getattr(avf, "AVCaptureDevice", None)
    fn = getattr(cls, "requestAccessForMediaType_completionHandler_",
                 None) if cls is not None else None
    if fn is None:
        return None, ("AVCaptureDevice.requestAccess is not available "
                      "in this AVFoundation — the prompt appears "
                      "when the microphone first opens")
    media_type = getattr(avf, "AVMediaTypeAudio", "soun")
    done = threading.Event()
    outcome: dict[str, bool] = {}

    def _completed(granted):
        outcome["granted"] = bool(granted)
        done.set()

    try:
        fn(media_type, _completed)
    except Exception as exc:  # noqa: BLE001 — a failed prompt is not a denial
        return None, (f"the microphone prompt could not be shown "
                      f"({type(exc).__name__}: {exc})")
    if not done.wait(timeout):
        return None, ("the microphone prompt is still open — answer "
                      "it, then try again")
    granted = outcome.get("granted", False)
    return granted, ("granted — macOS reports the microphone as on"
                     if granted else "not granted after the prompt")


_REQUESTERS = {
    "accessibility": _request_accessibility_ctypes,
    "screen_recording": _request_screen_recording_ctypes,
    "microphone": _request_microphone_pyobjc,
}


def request_permission(key, feature="", platform=None, requester=None,
                       data_dir=None, probe=None):
    """Show the system prompt for `key` once (first use), then
    re-probe the live state — the re-probe is authoritative, the
    prompt's own answer is advisory. Returns (ok, message):
    ok is True only when the live probe now says granted. A
    denial is recorded (rule 2); an unsettled answer or
    unshowable prompt lets the caller through (rule 4 — the
    feature's own probe is the backstop). Marks the grant as
    prompted-for this session. Never raises. `requester` is a
    test seam (a callable returning (granted: bool | None,
    detail)); without it the real prompting variant runs."""
    if key not in _PERMISSION_KEYS:
        return False, f"unknown macOS permission {key!r} — nothing was requested"
    plat = _effective_platform(platform)
    if plat != "darwin":
        return True, ""
    if key in _PROMPTED_THIS_SESSION:
        # Never prompt twice for the same grant in one session —
        # a direct second ask degrades to the Settings path.
        return False, denied_explanation(key, feature)
    _PROMPTED_THIS_SESSION.add(key)
    req = requester if requester is not None else _REQUESTERS.get(key)
    if req is None:
        # No programmatic prompt exists for this grant on this
        # machine (microphone without pyobjc): the feature's own
        # first use triggers the prompt natively.
        return True, ""
    try:
        _granted, _detail = req()
    except Exception:  # noqa: BLE001 — a broken requester is not a denial
        return True, ""
    state = _probe_state(key, plat, probe)
    if state == "granted":
        clear_denial(key, data_dir=data_dir)
        return True, ""
    if state == "denied":
        record_denial(key, feature, data_dir=data_dir)
        return False, denied_explanation(key, feature)
    # Unsettled: the prompt may still be open, or the probe
    # cannot tell yet. Let the call through — the feature's own
    # probe refuses honestly if the grant is really off.
    return True, ""


def ensure_permission(key, feature="", platform=None, requester=None,
                      data_dir=None, probe=None):
    """The first-use gate for one TCC grant. Returns (ok,
    message): ok is True when the feature may proceed, False
    with the plain-words refusal (Settings path included) when
    the grant is KNOWN denied. Rules (see the section header):
    granted proceeds (and clears any stale remembered denial);
    a remembered denial refuses without re-prompting; an
    unremembered denial prompts ONCE this session; a grant
    revoked mid-session is seen at the next call because the
    live state is re-probed every time. Off macOS this is a
    no-op (True, \"\"). Never raises."""
    if key not in _PERMISSION_KEYS:
        return False, f"unknown macOS permission {key!r} — nothing was requested"
    plat = _effective_platform(platform)
    if plat != "darwin":
        return True, ""
    state = _probe_state(key, plat, probe)
    if state == "granted":
        clear_denial(key, data_dir=data_dir)
        return True, ""
    if state == "denied":
        denials = load_denials(data_dir=data_dir)
        if key in denials or key in _PROMPTED_THIS_SESSION:
            if key not in denials:
                record_denial(key, feature, data_dir=data_dir)
            return False, denied_explanation(key, feature)
        return request_permission(key, feature, platform=plat,
                                  requester=requester, data_dir=data_dir,
                                  probe=probe)
    # Unknown: not yet asked (microphone NotDetermined), or a
    # probe that cannot tell. Already asked this session means
    # the prompt is open or unanswered — proceed and let the
    # feature's own probe decide; otherwise ask once.
    if key in _PROMPTED_THIS_SESSION:
        return True, ""
    return request_permission(key, feature, platform=plat,
                              requester=requester, data_dir=data_dir,
                              probe=probe)
