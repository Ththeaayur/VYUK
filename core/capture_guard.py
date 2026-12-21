"""
Capture guard for VYUK (v5.48, programme item 21 — core half).

Before this module, sense captures (screen, camera, microphone)
ran with no regard for WHAT was in front of the user: a screenshot
taken while a password manager or a banking page held the
foreground shipped those pixels to the brain, a webcam snapshot
or a microphone recording started on a model call alone, and
nothing on screen said a capture was live. This module is the
one place the capture rules now live:

  (a) Sensitive-window exclusion — a foreground denylist
      (password managers, authenticators, private-browsing
      windows, banking surfaces). foreground_capture_block()
      returns an honest reason string when the foreground window
      is denylisted, else None. The denylist applies to EVERY
      capture path — plain screenshots, screen_look / OCR frames
      and screen-watch frames included — and it is checked FIRST,
      before any approval below: an approval can never authorise
      capturing a denylisted window.

  (b) Per-session opt-in for captures that persist or sense
      privately — camera, microphone, and screenshots SAVED to a
      file. ensure_capture_allowed(kind) applies the configured
      policy (capture_policy: "ask-once" by default, "always-ask"
      or "pre-allowed"), asking the human through
      core.confirm_gate when the policy says to ask. The plain
      screenshot LOOK (take_screenshot with no save_path) is
      Tier-0 observe under the v5.46 design and deliberately does
      NOT go through here — it gains no ask; only the denylist
      (a) applies to it. Approvals are per kind and per session;
      note_new_session() (alias reset_session(), for the GUI's
      session-end hook) rotates the session token and clears
      them. DENIAL POLICY (a deliberate choice, v5.48): a denial
      is NOT remembered — the next capture of that kind asks
      again. A remembered denial would silently brick the camera
      for the rest of a session after one misclick, while a
      remembered approval is the whole point of "ask-once".

  (c) A capture indicator registry: handlers wrap the live
      capture in note_capture_started / note_capture_ended, and
      the registered listener (the GUI's on-screen "capturing"
      indicator) hears fn(kind, active) on every transition.
      Overlapping captures of one kind are counted, so the
      indicator only clears when the last one ends. Nothing here
      ever raises into a caller.

Foreground probe: the default probe composes the two seams the
codebase already trusts — core.input_guard._foreground_process_name
(the foreground process probe the shell gate uses) and
core.desktop.uia.foreground_title (the foreground title reader) — because
the denylist needs BOTH halves (process names AND title keywords)
and neither seam alone carries both. Suites replace the whole
probe with set_probe(); off Windows (or when neither seam can
answer) the probe yields (None, None) and nothing is blocked —
"unknown foreground" is never treated as "sensitive foreground".

Config is read DYNAMICALLY (this module never edits
core/config.py): capture_policy, capture_denylist_processes and
capture_denylist_title_keywords are read via getattr from
core.config (the module, then its `config` object) on every
call, falling back to the defaults below when unset. A configured
denylist MERGES into the defaults for that half (Tier 4: it used
to replace them wholesale, so a partial config silently dropped
the password-manager/banking entries).

v5.56 (Wave 2, Stream G — S-6 machinery extension; the v5.48
behaviour above is unchanged):
  (d) Sensitive-CONTENT denylist — the window denylist (a) guards
      WHERE a capture looks; this guards WHAT a capture-derived
      span may carry. contains_sensitive_content() flags a
      Verhoeff-valid Aadhaar number (v5.70, LA-6 — see section (d))
      and an OTP code in keyword context
      (LA-2 brief: the S-6 denylist gains Aadhaar/OTP patterns);
      content_capture_block() phrases the refusal, and check_text()
      is the guided-flow / screen-sight hook returning that
      refusal or None. A match REFUSES — the text is dropped,
      never redacted-and-continued.
  (e) Evidence-span gate — gate_evidence_span() / 
      evidence_span_allowed() are the primitives a span emitter
      calls BEFORE emitting a capture-derived span. The gate is
      prompt-free (it never asks the human mid-pipeline): it checks
      the foreground denylist, then the content denylist on the
      span's text, then — for capture kinds that need opt-in — that
      the session already holds an approval (recorded when the
      capture itself was allowed). On deny the span is DROPPED, not
      redacted-and-emitted, and the caller may record only a
      "blocked-sensitive" counter — never the span text.
      WIRING (coordinator-owned; this module only provides the
      primitives): the OB-1 span emitter must call
      gate_evidence_span() immediately before emitting any
      capture-derived span. The existing wired points are unchanged:
      screen_watch.tick() checks the foreground denylist per poll,
      and vision captures check it before grabbing. Future capture
      surfaces wire through ensure_capture_allowed() with the new
      kinds "occluded_screenshot" (PC-S2 occluded-window capture,
      Wave 5 bake-off — machinery only here) and "activity_stream"
      (CA-1, Wave 7) — same denylist-first + opt-in posture.
      Non-capture spans (tool-funnel spans etc.) NEVER call this
      gate; it is for capture-derived spans only, and an unknown
      source is denied fail-closed.
"""

from __future__ import annotations

import threading
import uuid

from .state_bus_producers import (
    emit_capture_finished,
    emit_capture_started,
)

# ---------------------------------------------------------------------------
# (a) The sensitive-window denylist — defaults
# ---------------------------------------------------------------------------

# Process names (compared lowercased, ".exe" stripped): password
# managers and authenticators, plus standard personal-finance /
# banking desktop apps whose windows hold credentials or account
# data by design.
DEFAULT_DENYLIST_PROCESSES = frozenset({
    "1password", "1password 7", "1password 8",
    "lastpass", "bitwarden", "keepass", "keepassxc",
    "dashlane", "nordpass", "roboform", "authy",
    "enpass", "keeper", "protonpass", "proton pass",
    "sticky password", "true key",
    "logonui", "lockapp", "credentialuibroker",
    # personal finance / banking companions
    "quicken", "moneydance", "gnucash",
})

# Title keywords (compared lowercased, substring): private-
# browsing chrome, vault web pages, and banking surfaces.
DEFAULT_DENYLIST_TITLE_KEYWORDS = frozenset({
    "password manager", "incognito", "inprivate",
    "private browsing", "private window",
    # vault / authenticator pages by name (browser titles carry
    # the app name when the vault is a web page)
    "1password", "lastpass", "bitwarden", "keepass", "dashlane",
    "password vault", "authenticator",
    # banking
    "online banking", "internet banking", "bank login",
    "banking login", "bank sign in", "bank sign-in",
    "online bank", "my bank account",
    # Tier 4: a bare bank-brand title matches none of the phrases
    # above, so ordinary banking tabs were capturable. "bank" as
    # a substring keyword closes that gap (fail-closed direction:
    # a lookalike title such as "Riverbank News" is refused too).
    "bank",
})

_CAPTURE_KIND_LABELS = {
    "camera": "Camera",
    "microphone": "Microphone",
    "screenshot_save": "Screenshot save",
    # GAPS-20 (D-10): the meeting's system-audio track — the other
    # side of the call, captured via the loopback session.
    "system_audio": "System audio",
}

_CAPTURE_KIND_TOOLS = {
    "camera": "webcam_snapshot (camera capture)",
    "microphone": "record_audio (microphone capture)",
    "screenshot_save": "take_screenshot (screenshot save)",
    "system_audio": "start_meeting (system-audio capture)",
}

_POLICIES = frozenset({"ask-once", "always-ask", "pre-allowed"})

_CAPTURE_KINDS = frozenset(_CAPTURE_KIND_LABELS)


def _normalise_kind(kind) -> str:
    text = str(kind or "").strip().lower()
    return "_".join(text.replace("-", " ").split())


class CaptureBlockedError(RuntimeError):
    """Raised by capture entries (core.desktop.vision) when the
    foreground window is denylisted. The message IS the honest
    refusal text from foreground_capture_block(); callers that
    already phrase capture failures as text (ocr_screen,
    screen_look, take_screenshot) surface it verbatim through
    their existing exception paths, so a blocked capture is
    never a silent empty result."""


# ---------------------------------------------------------------------------
# Config — read dynamically, never imported at module load
# ---------------------------------------------------------------------------


def _config_value(name: str, default=None):
    """getattr(name) from core.config — the module first, then
    its `config` AppConfig object — or `default` when neither
    carries it (or config can't be imported at all)."""
    try:
        from . import config as _cfg_mod
    except Exception:  # noqa: BLE001 — the guard must still run
        return default
    value = getattr(_cfg_mod, name, None)
    if value is not None:
        return value
    obj = getattr(_cfg_mod, "config", None)
    if obj is not None:
        value = getattr(obj, name, None)
        if value is not None:
            return value
    return default


def capture_policy() -> str:
    """The configured capture policy: "ask-once" (default),
    "always-ask" or "pre-allowed". An unknown configured value
    resolves to "ask-once" — the middle posture, never the
    loosest."""
    raw = str(_config_value("capture_policy", "ask-once")
              or "ask-once").strip().lower()
    return raw if raw in _POLICIES else "ask-once"


def _denylist_additions(configured) -> frozenset:
    if isinstance(configured, str):
        entries = [configured]
    elif isinstance(configured, (list, tuple, set, frozenset)):
        entries = list(configured)[:1000]
    else:
        entries = [configured]
    return frozenset(
        entry.strip().lower()[:500] for entry in entries
        if isinstance(entry, str) and entry.strip())


def _denylist_processes() -> frozenset:
    # Phase 19 item 10 (D5, R-19-10a): user config may ADD to the
    # denylist, never replace it. The old replacement semantics let
    # a config silently drop a default entry and weaken the guard;
    # a replacement-shaped config is now read as additions, and
    # denylist_config_status() reports that the defaults are intact.
    configured = _config_value("capture_denylist_processes", None)
    if configured is None:
        return DEFAULT_DENYLIST_PROCESSES
    return DEFAULT_DENYLIST_PROCESSES | _denylist_additions(configured)


def _denylist_title_keywords() -> frozenset:
    # Phase 19 item 10 (D5): additive-only, as above.
    configured = _config_value("capture_denylist_title_keywords", None)
    if configured is None:
        return DEFAULT_DENYLIST_TITLE_KEYWORDS
    return (DEFAULT_DENYLIST_TITLE_KEYWORDS
            | _denylist_additions(configured))


def denylist_config_status() -> dict:
    """Whether the configured denylist is additive-only (it always
    is now): the defaults are intact and the configured entries are
    additions on top. A config that tried to replace the list is
    reported, not silently migrated — the defaults were kept."""
    proc = _config_value("capture_denylist_processes", None)
    titles = _config_value("capture_denylist_title_keywords", None)
    def _shown(value):
        if value is None:
            return []
        if isinstance(value, str):
            return [value]
        if isinstance(value, (list, tuple, set, frozenset)):
            return [entry for entry in value
                    if isinstance(entry, str)]
        return []

    return {
        "additive_only": True,
        "defaults_intact": True,
        "configured_processes": _shown(proc),
        "configured_title_keywords": _shown(titles),
        "effective_processes": sorted(_denylist_processes()),
        "effective_title_keywords": sorted(_denylist_title_keywords()),
    }


# ---------------------------------------------------------------------------
# Foreground probe — injectable seam (input_guard's pattern)
# ---------------------------------------------------------------------------

_probe = None  # () -> (process_name | None, title | None) | None


def set_probe(fn) -> None:
    """Replace the foreground probe (test seam). fn() returns
    (process_name, title) — either half may be None — or a dict
    with "process"/"process_name" and "title" keys, or None when
    the foreground is unknown. Pass None to restore the default
    probe."""
    global _probe
    _probe = fn


def clear_probe() -> None:
    """Restore the default foreground probe."""
    set_probe(None)


# Backwards/forwards-compatible alias: suites in neighbouring
# modules use both spellings for seam resets.
reset_probe = clear_probe


def _default_probe():
    """(process_name, title) of the foreground window from the
    codebase's existing seams: input_guard's process probe +
    uia's title reader, each independently guarded. (None, None)
    off Windows or when neither seam can answer."""
    proc = None
    title = None
    try:
        from . import input_guard

        proc = input_guard._foreground_process_name()
    except Exception:  # noqa: BLE001 — unknown is a normal answer
        proc = None
    try:
        from .desktop import uia  # Phase 3 D4b: uia hub moved to core/desktop/

        title = uia.foreground_title()
    except Exception:  # noqa: BLE001
        title = None
    return proc, title


def foreground_info():
    """(process_name | None, title | None) for the foreground
    window via the active probe; (None, None) when unknown.
    Never raises."""
    probe = _probe
    try:
        if probe is not None:
            result = probe()
        else:
            result = _default_probe()
    except Exception:  # noqa: BLE001 — a broken probe is "unknown"
        return None, None
    if result is None:
        return None, None
    if isinstance(result, dict):
        proc = result.get("process") or result.get("process_name")
        title = result.get("title")
        return (proc if isinstance(proc, str) else None,
                title if isinstance(title, str) else None)
    if isinstance(result, (str, bytes, dict)) \
            or not isinstance(result, (list, tuple)) \
            or len(result) != 2:
        return None, None
    proc, title = result
    return (proc if isinstance(proc, str) else None,
            title if isinstance(title, str) else None)


_CONFUSABLES = {
    "\u0430": "a", "\u0435": "e", "\u043e": "o",
    "\u0440": "p", "\u0441": "c", "\u0445": "x",
    "\u0443": "y", "\u0456": "i", "\u0458": "j",
    "\u0455": "s", "\u04bb": "h", "\u043a": "k",
    "\u043c": "m", "\u043d": "h", "\u0442": "t",
    "\u0432": "b", "\u03b1": "a", "\u03b5": "e",
    "\u03bf": "o", "\u03c1": "p", "\u03c4": "t",
    "\u03bd": "v", "\u03ba": "k", "\u03c7": "x",
    "\u0454": "e", "\u0433": "r", "\u0434": "d",
    "\u0437": "3", "\u0451": "e",
}


def _fold_text(text) -> str:
    import unicodedata

    cleaned = unicodedata.normalize("NFKD", text)
    cleaned = "".join(
        ch for ch in cleaned
        if unicodedata.category(ch) not in ("Cf", "Mn", "Me"))
    return "".join(_CONFUSABLES.get(ch, ch)
                   for ch in cleaned.casefold())


def _normalise_process(name) -> str:
    if not isinstance(name, str):
        return ""
    text = _fold_text(name)
    text = text.strip().strip('"').strip()
    text = text.replace("\\", "/").rsplit("/", 1)[-1]
    text = text.strip().rstrip(". ")
    while text.endswith(".exe"):
        text = text[:-4].rstrip(". ")
    return text


def _normalise_title(text) -> str:
    if not isinstance(text, str):
        return ""
    return " ".join(_fold_text(text).split())


def _flat_echo(text, cap=80) -> str:
    import unicodedata

    cleaned = "".join(
        ch for ch in str(text)
        if unicodedata.category(ch) not in ("Cf", "Cc", "Cs"))
    return " ".join(cleaned.split())[:cap]


def _compact_text(text: str) -> str:
    return "".join(ch for ch in text if ch.isalnum())


_DENYLIST_NORMALISED: dict = {}


def _normalised_denylist():
    processes = _denylist_processes()
    keywords = _denylist_title_keywords()
    key = (processes, keywords)
    cached = _DENYLIST_NORMALISED.get(key)
    if cached is not None:
        return cached
    proc_entries = []
    for entry in processes:
        known = _normalise_process(entry)
        compact_known = "".join(
            ch for ch in known if ch not in "-_ .()")
        proc_entries.append((entry, known, compact_known))
    keyword_entries = []
    for keyword in keywords:
        needle = _normalise_title(keyword)
        keyword_entries.append(
            (keyword, needle, _compact_text(needle)))
    cached = (proc_entries, keyword_entries)
    if len(_DENYLIST_NORMALISED) >= 4:
        _DENYLIST_NORMALISED.clear()
    _DENYLIST_NORMALISED[key] = cached
    return cached


def window_capture_block(process_name=None, title=None) -> str | None:
    """The denylist reason for an arbitrary window (by process
    name and/or title), else None (proceed). Never raises; an
    unknown process/title is NOT blocked. This is the per-window
    form of the foreground gate below — a caller that already
    knows which window it is about to read (e.g. a focus search
    OCRing one candidate rect at a time) checks each candidate
    through here instead of only the foreground."""
    try:
        proc_entries, keyword_entries = _normalised_denylist()
        proc = _normalise_process(process_name)
        if proc:
            compact_proc = "".join(
                ch for ch in proc if ch not in "-_ .()")
            for entry, known, compact_known in proc_entries:
                if proc == known or (
                        compact_known
                        and compact_proc.startswith(compact_known)
                        and (len(compact_proc) == len(compact_known)
                             or compact_proc[
                                 len(compact_known)].isalpha()
                             or compact_proc[
                                 len(compact_known)].isdigit())):
                    return (
                        f"capture refused — the window belongs to "
                        f"'{_flat_echo(process_name)}', which is on the "
                        "sensitive-window denylist (password managers, "
                        "authenticators and banking apps are never "
                        "captured).")
        lowered = _normalise_title(title)
        if lowered:
            compact_title = _compact_text(lowered)
            for keyword, needle, compact_needle in keyword_entries:
                if needle and (needle in lowered or (
                        len(compact_needle) >= 4
                        and compact_needle in compact_title)):
                    return (
                        f"capture refused — the window "
                        f"('{_flat_echo(title)}') matches the "
                        "sensitive-window denylist keyword "
                        f"'{_flat_echo(keyword)}' (private browsing, "
                        "password vaults and banking pages are never "
                        "captured).")
        return None
    except Exception:  # noqa: BLE001
        return ("capture refused — VYUK could not check the "
                "sensitive-window denylist, so it will not "
                "capture until that check works again.")


_windows_probe = None


def set_windows_probe(fn) -> None:
    """Replace the visible-windows probe (test seam). fn()
    returns a list of (process_name, title) pairs for every
    visible window across all monitors, or None when the
    windows cannot be enumerated. Pass None to restore the
    default probe."""
    global _windows_probe
    _windows_probe = fn


def clear_windows_probe() -> None:
    """Restore the default visible-windows probe."""
    set_windows_probe(None)


def _default_windows_probe():
    """[(process_name | None, title)] for visible titled
    windows on every monitor, or None when enumeration is
    unavailable. Titles come from the window lister the
    desktop control already trusts; process names are resolved
    per window on Windows (the denylist's process half needs
    them — a password manager's title may say nothing)."""
    try:
        from .desktop.control_window import _enum_windows

        windows = _enum_windows()
    except Exception:  # noqa: BLE001 — unavailable, not empty
        return None
    if windows is None or not isinstance(windows, (list, tuple)):
        return None
    out = []
    for item in windows:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        hwnd, title = item
        out.append((_window_process_name(hwnd),
                    title if isinstance(title, str) else None,
                    _window_rect(hwnd)))
    return out


def _window_process_name(hwnd):
    """Process name owning one window handle, or None. Windows
    only, same ctypes + psutil shape as the foreground probe;
    never raises and never logs the name."""
    try:
        import ctypes
        import sys

        if sys.platform != "win32" or not isinstance(hwnd, int):
            return None
        user32 = ctypes.windll.user32
        pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None
        import psutil

        return psutil.Process(pid.value).name()
    except Exception:  # noqa: BLE001 — unknown process, title still checked
        return None


def _window_rect(hwnd):
    try:
        import ctypes
        import sys

        if sys.platform != "win32" or not isinstance(hwnd, int):
            return None
        rect = ctypes.wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(
                hwnd, ctypes.byref(rect)):
            return None
        return (int(rect.left), int(rect.top),
                int(rect.right), int(rect.bottom))
    except Exception:
        return None


def _probe_windows():
    probe = _windows_probe
    try:
        result = probe() if probe is not None \
            else _default_windows_probe()
    except Exception:  # noqa: BLE001
        return None
    if result is None or not isinstance(result, (list, tuple)):
        return None
    return result


def _window_entry(item, with_rect):
    if isinstance(item, dict):
        proc = item.get("process") or item.get("process_name")
        title = item.get("title")
        rect = item.get("rect") if with_rect else None
    elif isinstance(item, (list, tuple)) and len(item) >= 2:
        proc, title = item[0], item[1]
        rect = item[2] if with_rect and len(item) > 2 else None
    else:
        return None
    if proc is not None and not isinstance(proc, str):
        proc = None
    if title is not None and not isinstance(title, str):
        title = None
    if with_rect:
        return proc, title, _clean_rect(rect)
    return proc, title


def _clean_rect(rect):
    if rect is None or isinstance(rect, (str, bytes, dict)) \
            or not isinstance(rect, (list, tuple)) \
            or len(rect) != 4:
        return None
    values = []
    for value in rect:
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)) \
                or value != value \
                or value in (float("inf"), float("-inf")):
            return None
        values.append(value)
    if values[2] <= values[0] or values[3] <= values[1]:
        return None
    return tuple(values)


def visible_windows_info():
    """[(process_name | None, title | None)] across all
    monitors via the active probe, or None when enumeration is
    unavailable. Never raises."""
    result = _probe_windows()
    if result is None:
        return None
    out = []
    for item in result:
        entry = _window_entry(item, with_rect=False)
        if entry is None:
            return None
        out.append(entry)
    return out


def visible_windows_rects_info():
    result = _probe_windows()
    if result is None:
        return None
    out = []
    for item in result:
        entry = _window_entry(item, with_rect=True)
        if entry is None:
            return None
        out.append(entry)
    return out


def _clean_bbox(bbox):
    if isinstance(bbox, (str, bytes, dict)) \
            or not isinstance(bbox, (list, tuple)) \
            or len(bbox) != 4:
        return None
    values = []
    for value in bbox:
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)) \
                or value != value \
                or value in (float("inf"), float("-inf")):
            return None
        values.append(value)
    return (min(values[0], values[2]), min(values[1], values[3]),
            max(values[0], values[2]), max(values[1], values[3]))


def foreground_capture_block(full_screen: bool = False,
                             bbox=None) -> str | None:
    """The denylist gate every capture path calls FIRST: an
    honest reason string when the foreground window is a
    sensitive window, else None (proceed). Never raises; an
    unknown foreground (off-Windows, no seam) is NOT blocked
    for a foreground-scoped capture.

    full_screen=True (Batch 6, F-42) is for captures whose
    pixels span every monitor: every visible window is checked
    against the denylist, not just the foreground one, so a
    password manager open on a second monitor blocks the grab.
    When the foreground is unknown AND the windows cannot be
    enumerated, a full-screen capture fails closed with a plain
    reason — unverifiable is not the same as safe. A successful
    enumeration that finds no denylisted window is the proof
    that lets an unknown-foreground full-screen capture proceed."""
    try:
        proc_raw, title_raw = foreground_info()
    except Exception:  # noqa: BLE001
        proc_raw, title_raw = None, None
    blocked = window_capture_block(proc_raw, title_raw)
    if blocked is not None:
        return blocked + " Bring a different window to the front and try again."
    if not full_screen and bbox is None:
        return None
    windows = visible_windows_rects_info()
    if windows is None:
        return (
            "capture refused — VYUK could not tell which "
            "windows are open, so it cannot check the "
            "sensitive-window denylist before this "
            "capture. Bring the window you want captured to "
            "the front and try again.")
    clean_bbox = _clean_bbox(bbox) if bbox is not None else None
    for proc, title, rect in windows:
        if not full_screen and bbox is not None \
                and rect is not None and clean_bbox is not None:
            overlaps = not (
                rect[2] <= clean_bbox[0]
                or rect[0] >= clean_bbox[2]
                or rect[3] <= clean_bbox[1]
                or rect[1] >= clean_bbox[3])
            if not overlaps:
                continue
        if not _normalise_process(proc) \
                and not _normalise_title(title):
            return (
                "capture refused \u2014 VYUK could not tell "
                "what one of the open windows is, so it cannot "
                "check the sensitive-window denylist before "
                "this capture. Bring the window you want "
                "captured to the front and try again.")
        blocked = window_capture_block(proc, title)
        if blocked is not None:
            scope = ("a full-screen capture" if full_screen
                     else "this capture")
            return (
                blocked + " It is open on one of your screens, "
                f"and {scope} would include it. "
                "Close or minimise it and try again.")
    return None


# ---------------------------------------------------------------------------
# (b) Per-session opt-in state
# ---------------------------------------------------------------------------

_lock = threading.Lock()
_session_token = uuid.uuid4().hex
_approved_kinds: set = set()


def current_session_token() -> str:
    """The current capture-session token (rotated by
    note_new_session)."""
    with _lock:
        return _session_token


def note_new_session() -> str:
    """Start a new capture session: rotate the session token and
    clear every per-kind approval, so the next camera / mic /
    screenshot-save capture asks afresh under "ask-once".
    Returns the new token."""
    global _session_token
    with _lock:
        _session_token = uuid.uuid4().hex
        _approved_kinds.clear()
        return _session_token


# The GUI's session-end hook name for the same operation (the
# coordinator's wiring calls reset_session()).
reset_session = note_new_session


def is_capture_approved(kind: str) -> bool:
    """True when `kind` already holds a session approval."""
    with _lock:
        return _normalise_kind(kind) in _approved_kinds


def revoke_capture_approval(kind: str) -> bool:
    """Drop one kind's session approval (PF-18 batch 1).

    Called when a durable permission flips to denied, so no ask-once
    approval survives the flip — the next capture of that kind asks
    afresh (and, for a denied PF-18 id, the funnel refuses first).
    Unlike note_new_session, this clears ONE kind, not the whole
    session: a mic denial must not lapse unrelated approvals.
    Returns True when an approval was actually present.
    """
    with _lock:
        kind = _normalise_kind(kind)
        if kind in _approved_kinds:
            _approved_kinds.discard(kind)
            return True
        return False


def _ask_human(kind: str) -> bool:
    """One confirm_gate ask for `kind`; False on any failure
    (no handler, denial, gate error) — the gate itself is
    default-deny, and this wrapper keeps that posture."""
    tool_name = _CAPTURE_KIND_TOOLS.get(
        str(kind), f"capture ({kind} capture)")
    try:
        from . import confirm_gate

        return bool(confirm_gate.request_confirmation(
            tool_name, {"kind": str(kind)}))
    except Exception:  # noqa: BLE001 — a broken gate denies
        return False


def ensure_capture_allowed(kind: str) -> tuple[bool, str]:
    """(allowed, message) for one capture of `kind` ("camera",
    "microphone", "screenshot_save" or "system_audio").

    GAPS-20 (D-10): "system_audio" has NO durable pre-check below
    — there is no "system_audio" id in permission_grants'
    PERMISSION_IDS, so no durable Settings toggle exists for it
    yet; adding one is a grants-schema + Settings change, a
    permission-boundary decision (the PF-18 ruling is still owed
    for the same shape). The ask flow + the denylist are its gate
    until then: a "system_audio" capture always asks per the
    configured policy, and a denylisted foreground refuses it
    like any other kind.

    PF-18 batch 2: before all of that, a durable camera denial
    (data/permission_grants.json) refuses with the Settings reason
    — the standing posture outranks the session ask, and the
    refusal is deterministic (no foreground dependency). PF-18
    batch 3 supersedes the batch-2 scope note: "microphone" now
    consults the durable store here too (mic-at-guard symmetry —
    a direct handler call bypassing the funnel must not bypass
    the durable grant). PF-18 batch 4 supersedes the batch-3 scope
    note: "screenshot_save" now consults the durable store here
    too, for the screen id — the save path is the only guard-gated
    screen path (the plain look is Tier-0 observe, denylist only,
    and its enforcement is the funnel choke point). A consult
    failure fails closed (refuses).
    Order is fixed: the sensitive-window denylist (a) is honoured
    FIRST — a denylisted foreground refuses regardless of policy
    or prior approvals. Then the configured policy decides:
      * "pre-allowed" — never asks;
      * "always-ask"  — asks every time, remembers nothing;
      * "ask-once"    — asks once per kind per session; an
        approval is remembered for the session, a DENIAL IS NOT
        (the next capture asks again — see the module docstring).
    `message` is "" when allowed, else the honest refusal text in
    the caller's own voice."""
    kind = _normalise_kind(kind)
    # Tier 4: the sensitive-window denylist is honoured FIRST, as
    # the docstring states — the durable-grant pre-checks below
    # used to run before it, so a denylisted foreground yielded a
    # "switched off in Settings" refusal instead of the denylist
    # reason. Both paths refuse; only the message changes.
    blocked = foreground_capture_block()
    if blocked is not None:
        return False, blocked
    if kind not in _CAPTURE_KINDS:
        return False, (
            "capture refused - VYUK does not recognise that "
            "kind of capture, so nothing was captured.")
    if kind == "camera":
        # PF-18 batch 2: durable camera denial refuses at the guard
        # too, consistent with the funnel refusal. Lazy import: the
        # grants module is stdlib-only, so this cannot cycle; a
        # consult failure fails closed (a broken store must never
        # silently open the camera).
        # Settings redesign (2026-11-16, R1): a voice session
        # grant widens ONLY the fail-closed default read, live
        # origin only, never a stored denial — the same rule as
        # the funnel's check_tool (see
        # permission_grants.session_grant_allows). A stored
        # denial still refuses here.
        try:
            from . import permission_grants as _pg

            _cam_denied = _pg.get_state("camera") == "denied" \
                and not _pg.session_grant_allows("camera")
            # F-F301: never decided is off by default, not switched
            # off by the user — the refusal must say so.
            _cam_never = _pg.permission_never_decided("camera")
        except Exception:  # noqa: BLE001 — fail closed, never open
            _cam_denied = True
            _cam_never = False
        if _cam_denied:
            if _cam_never:
                return False, (
                    "Camera has never been granted, so nothing was "
                    "captured. To use it, switch camera on in "
                    "Settings.")
            return False, (
                "Camera is switched off in Settings, so nothing "
                "was captured. To use it again, switch camera back "
                "on in Settings.")
    if kind == "microphone":
        # Mac Phase 6 (Group C): the microphone is a first-use
        # TCC grant — the first mic capture asks once, with the
        # plain-words explanation, and a remembered denial
        # refuses here with the Settings path instead of
        # re-prompting. Off macOS this is a no-op, and a flow
        # fault falls through to the existing in-app checks and
        # the mic open below (whose permission error is still
        # classified honestly) — the TCC flow must never be the
        # thing that breaks voice.
        try:
            from . import macos_permissions as _mp

            _tcc_ok, _tcc_why = _mp.ensure_permission(
                "microphone", "hear your spoken commands")
            if not _tcc_ok:
                return False, _tcc_why
        except Exception:  # noqa: BLE001 — flow fault never sinks the mic
            pass
        # PF-18 batch 3: mic-at-guard symmetry, mirroring the camera
        # pre-check above. A direct handler call bypassing the funnel
        # (record_audio) must not bypass the durable mic grant — the
        # funnel covers tool calls, the guard covers direct calls, and
        # D2's "off means no session can exist" holds on both paths.
        # The sidecar's guard call refuses here too, intended: a
        # denied mic means no capture session can exist. Lazy import:
        # the grants module is stdlib-only, so this cannot cycle; a
        # consult failure fails closed (a broken store must never
        # silently open the microphone).
        try:
            from . import permission_grants as _pg

            _mic_denied = _pg.get_state("microphone") == "denied"
            # F-F301: never decided is off by default, not switched
            # off by the user — the refusal must say so.
            _mic_never = _pg.permission_never_decided("microphone")
        except Exception:  # noqa: BLE001 — fail closed, never open
            _mic_denied = True
            _mic_never = False
        if _mic_denied:
            # Mac Phase 2: on macOS the refusal names the exact
            # Settings path — the generic "in Settings" is not
            # enough for a stranger on a Mac. The helper returns
            # None off macOS, so Windows text is byte-identical.
            _settings = "Settings"
            try:
                from . import macos_permissions as _mp

                if _mp.mic_denied_hint() is not None:
                    _settings = ("System Settings → Privacy & Security "
                                 "→ Microphone → VYUK")
            except Exception:  # noqa: BLE001 — a helper fault
                pass           # never changes the refusal
            if _mic_never:
                return False, (
                    "Microphone has never been granted, so nothing "
                    "was captured. To use it, switch microphone on "
                    f"in {_settings}.")
            return False, (
                "Microphone is switched off in Settings, so nothing "
                "was captured. To use it again, switch microphone "
                f"back on in {_settings}.")
    if kind == "screenshot_save":
        # PF-18 batch 4: durable screen denial refuses at the guard
        # too, mirroring camera/mic — but ONLY for the save path,
        # which is the one screen path gated by this guard (the
        # plain look is Tier-0 observe with no guard call, and its
        # enforcement is the funnel choke point). A direct handler
        # call saving a screenshot must not bypass the durable
        # screen grant. Lazy import: the grants module is
        # stdlib-only, so this cannot cycle; a consult failure
        # fails closed (a broken store must never silently save a
        # screenshot).
        try:
            from . import permission_grants as _pg

            _screen_denied = _pg.get_state("screen") == "denied"
            # F-F301: never decided is off by default, not switched
            # off by the user — the refusal must say so.
            _screen_never = _pg.permission_never_decided("screen")
        except Exception:  # noqa: BLE001 — fail closed, never open
            _screen_denied = True
            _screen_never = False
        if _screen_denied:
            if _screen_never:
                return False, (
                    "Screen has never been granted, so nothing was "
                    "captured. To use it, switch screen on in "
                    "Settings.")
            return False, (
                "Screen is switched off in Settings, so nothing "
                "was captured. To use it again, switch screen back "
                "on in Settings.")
    policy = capture_policy()
    if policy == "pre-allowed":
        return True, ""
    if policy == "ask-once":
        with _lock:
            if kind in _approved_kinds:
                return True, ""
    if _ask_human(kind):
        if policy == "ask-once":
            with _lock:
                _approved_kinds.add(kind)
        return True, ""
    label = _CAPTURE_KIND_LABELS.get(kind, kind.capitalize())
    return False, (
        f"{label} capture was not confirmed, so nothing was "
        f"captured — the confirmation prompt was declined, timed "
        f"out, or no confirmation handler is available.")


# ---------------------------------------------------------------------------
# (c) Capture indicator registry
# ---------------------------------------------------------------------------

_indicator_listener = None  # fn(kind: str, active: bool) | None
_active_counts: dict = {}


def set_indicator_listener(fn) -> None:
    """Register the capture-indicator listener (the GUI's
    on-screen indicator). fn(kind, active) is called on every
    note_capture_started / note_capture_ended with the kind's
    resulting active state. Pass None to clear. A raising
    listener never breaks a capture."""
    global _indicator_listener
    _indicator_listener = fn


def clear_indicator_listener() -> None:
    """Unregister the capture-indicator listener."""
    set_indicator_listener(None)


def active_captures() -> frozenset:
    """The kinds with a capture currently live (count > 0)."""
    with _lock:
        return frozenset(k for k, n in _active_counts.items() if n > 0)


def is_capture_active(kind: str) -> bool:
    with _lock:
        return int(_active_counts.get(
            _normalise_kind(kind), 0)) > 0


def _fire_indicator(kind: str, active: bool) -> None:
    listener = _indicator_listener
    if listener is None:
        return
    try:
        listener(str(kind), bool(active))
    except Exception:  # noqa: BLE001 — the indicator is a display;
        pass  # it must never sink the capture it reports


def note_capture_started(kind: str) -> None:
    """Mark one capture of `kind` live and notify the indicator.
    Nested/overlapping captures of the same kind are counted —
    the kind stays active until the matching number of
    note_capture_ended calls. Never raises."""
    kind = _normalise_kind(kind)
    with _lock:
        _was_active = int(_active_counts.get(kind, 0)) > 0
        _active_counts[kind] = int(_active_counts.get(kind, 0)) + 1
    _fire_indicator(kind, True)
    # Command Deck Phase D: exactly one Started per 0→1 transition
    # (overlapping captures of one kind share it).
    if not _was_active:
        emit_capture_started(kind)


def note_capture_ended(kind: str) -> None:
    """Mark one capture of `kind` finished and notify the
    indicator with the kind's resulting state (still active when
    another overlapping capture of the same kind is live).
    Never raises; an unmatched end is a no-op beyond the
    notification floor at zero."""
    kind = _normalise_kind(kind)
    with _lock:
        _was_active = int(_active_counts.get(kind, 0)) > 0
        remaining = int(_active_counts.get(kind, 0)) - 1
        if remaining > 0:
            _active_counts[kind] = remaining
        else:
            _active_counts.pop(kind, None)
            remaining = 0
    _fire_indicator(kind, remaining > 0)
    # Command Deck Phase D: exactly one Finished per 1→0 transition.
    # An unmatched end (nothing live) emits nothing — it is a
    # no-op, not a finished capture.
    if _was_active and remaining == 0:
        emit_capture_finished(kind)


# ---------------------------------------------------------------------------
# (d) Sensitive-content denylist — v5.56 (Wave 2, Stream G),
#     v5.70 (Life Admin track, LA-6 / S-6)
# ---------------------------------------------------------------------------
# The window denylist guards WHERE a capture looks; this guards WHAT
# a capture-derived span may carry (OCR text, transcripts, watcher
# summaries). Two patterns, both conservative by design:
#   * Aadhaar number: a 12-digit run (12 continuous digits, or
#     4-4-4 groups joined by spaces, hyphens and/or dots — OCR
#     output has irregular spacing, so any run of those separators
#     counts) that ALSO passes the Verhoeff checksum Aadhaar
#     numbers carry (verhoeff_valid(), written here from the
#     published tables — no dependency). v5.56 flagged ANY
#     12-digit run; v5.70 narrows it, because a bare 12-digit run
#     that fails the checksum cannot be an Aadhaar number and
#     flagging it dropped innocent spans (order IDs, counts). A 10-digit phone number
#     does NOT match; a 16-digit card number does not match as a
#     whole (\b anchors the run, and its 12-digit substrings are
#     not separately matched either). MASKED FORMS ARE NOT
#     SECRETS AND MUST NOT MATCH: "XXXX XXXX 0123",
#     "**** **** 0123" and "ending in 0123" carry only the last 4
#     digits, which are not enough to identify anyone — the
#     pattern needs 12 digits, so masked forms pass by
#     construction, not by special-casing.
#   * OTP code: a 4-8 digit code within 40 non-digit characters
#     AFTER an OTP keyword. The keyword list is deliberately
#     tight (documented in _OTP_KEYWORDS): "otp", "one-time /
#     one time password", "one-time / one time code", and
#     "verification code" — the phrasings OTP messages arrive
#     in. A bare 6-digit number does NOT match — without the
#     keyword it could be a count, a year fragment, or anything
#     else, and blocking every short number would gut watcher
#     spans. The keyword window is one-directional (keyword
#     before code, the shape OTP messages arrive in); a code
#     printed BEFORE the word "otp" does not match.
# REFUSAL, NOT REDACTION: a match refuses the whole text —
# check_text() returns the refusal string, gate_evidence_span()
# drops the span — and there is NO redacted-output path for
# these classes anywhere in this module (no mask/redact helper
# exists for them). A dropped span is recoverable; a leaked or
# half-masked ID is not.

import re as _re

# Tier 4: one-or-more separators (space, hyphen, OR dot) between
# groups — OCR output routinely has irregular spacing, so double
# spaces and dots evaded the old single-optional-separator class.
# Zero separators still match (the `*` keeps the continuous
# 12-digit shape the v5.56 comment promises); the finding's
# literal `+` would have dropped that shape.
_AADHAAR_RE = _re.compile(r"\b\d{4}[\s\-.]*\d{4}[\s\-.]*\d{4}\b")

# OTP context keywords — tight by design (see the header note).
# Word-boundaried, so "otp" inside another word never fires.
_OTP_KEYWORDS = (
    r"otp",
    r"one[\s\-]time password",
    r"one[\s\-]time code",
    r"verification code",
)

_OTP_RE = _re.compile(
    r"\b(?:" + "|".join(_OTP_KEYWORDS) + r")"
    r"[^\d]{0,40}?"
    r"\b(\d{4,8})\b",
    _re.IGNORECASE)

# Verhoeff checksum tables (the standard published tables).
# d: multiplication; p: permutation (period 8); inv: inverse.
_VERHOEFF_D = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 2, 3, 4, 0, 6, 7, 8, 9, 5),
    (2, 3, 4, 0, 1, 7, 8, 9, 5, 6),
    (3, 4, 0, 1, 2, 8, 9, 5, 6, 7),
    (4, 0, 1, 2, 3, 9, 5, 6, 7, 8),
    (5, 9, 8, 7, 6, 0, 4, 3, 2, 1),
    (6, 5, 9, 8, 7, 1, 0, 4, 3, 2),
    (7, 6, 5, 9, 8, 2, 1, 0, 4, 3),
    (8, 7, 6, 5, 9, 3, 2, 1, 0, 4),
    (9, 8, 7, 6, 5, 4, 3, 2, 1, 0),
)
_VERHOEFF_P = (
    (0, 1, 2, 3, 4, 5, 6, 7, 8, 9),
    (1, 5, 7, 6, 2, 8, 3, 0, 9, 4),
    (5, 8, 0, 3, 7, 9, 6, 1, 4, 2),
    (8, 0, 1, 3, 2, 4, 9, 6, 7, 5),
    (9, 1, 3, 2, 4, 0, 6, 7, 5, 8),
    (4, 9, 2, 5, 0, 6, 7, 8, 1, 3),
    (2, 7, 6, 1, 9, 0, 8, 4, 3, 5),
    (7, 4, 8, 0, 6, 3, 5, 9, 2, 1),
)
_VERHOEFF_INV = (0, 4, 3, 2, 1, 5, 6, 7, 8, 9)


def verhoeff_valid(number) -> bool:
    """Pure Verhoeff checksum check (stdlib only, no I/O).

    True when `number` is all digits and its Verhoeff checksum
    is zero — the property real Aadhaar numbers carry. Non-digit,
    empty, or unprintable input is False, never an exception."""
    try:
        digits = str(number)
    except Exception:  # noqa: BLE001 — unprintable input is not valid
        return False
    if not digits or not digits.isdigit():
        return False
    check = 0
    for i, ch in enumerate(reversed(digits)):
        check = _VERHOEFF_D[check][_VERHOEFF_P[i % 8][ord(ch) - 48]]
    return check == 0


def _aadhaar_match_valid(match) -> bool:
    """True when one _AADHAAR_RE match is a real Aadhaar shape:
    exactly 12 digits once its space/hyphen separators are
    stripped, passing the Verhoeff checksum."""
    digits = _re.sub(r"[\s\-.]", "", match.group(0))
    return len(digits) == 12 and verhoeff_valid(digits)


def contains_sensitive_content(text) -> str | None:
    """The sensitive-content label in `text`, or None.

    Returns "aadhaar-like number" (Aadhaar checked first — the
    label is kept from v5.56 so existing callers' wording is
    unchanged; since v5.70 it means Verhoeff-valid only) or
    "otp code". Never raises; non-string input is treated as
    empty.
    """
    try:
        content = "" if text is None else str(text)
    except Exception:  # noqa: BLE001 — unprintable input is not content
        return None
    for match in _AADHAAR_RE.finditer(content):
        if _aadhaar_match_valid(match):
            return "aadhaar-like number"
    if _OTP_RE.search(content):
        return "otp code"
    return None


def check_text(text) -> str | None:
    """Guided-flow / screen-sight hook (v5.70, LA-6): the honest
    refusal string when `text` carries sensitive content, else
    None. Callers REFUSE on a non-None return — they drop the
    text and surface this string; they never redact-and-continue
    (no redacted-output path exists for these classes).

    WIRING: capture-derived SPANS already reach this through
    gate_evidence_span() / evidence_span_allowed() below. The raw
    OCR return path calls it too: core/desktop/control_system.py
    ocr_screen (lines ~650-658) calls check_text() fail-closed,
    so OCR text is screened at return, not only once it becomes
    a span. (Tier 4: this docstring used to say the OCR hook did
    NOT yet exist — it has landed; the code was already correct.)"""
    label = contains_sensitive_content(text)
    if label is None:
        return None
    return (
        f"capture-derived content refused — the text contains an "
        f"{label}, which the sensitive-content denylist never lets "
        f"a span carry. Nothing from this capture was emitted.")


def content_capture_block(text) -> str | None:
    """Honest refusal string when `text` carries sensitive content
    (v5.56 name, kept; since v5.70 it delegates to check_text)."""
    return check_text(text)


# ---------------------------------------------------------------------------
# Phase 19 item 10 — the privacy flip (denylist -> allowlist)
#
# The flip is NOT "delete the denylist and write an allowlist". It is
# a two-ring shape on the guard that exists:
#   D1 outer ring (allowlist of purposes): a capture/read is allowed
#      only when it serves the CURRENT TASK's stated need. The scope
#      is the rect/window/file the task named, never "the whole
#      screen, just in case".
#   D2 inner ring (the denylist survives): even a task-needing read
#      is refused if the foreground is denylisted or the span matches
#      a sensitive-content pattern. The denylist is the floor.
#   D3 sensitive-by-default classes: banking, medical, intimate are
#      covered by default — a read whose target is one of these
#      classes requires the task to NAME the class. Classification is
#      by source + content signals the guard already has.
#
# Deliberate split, recorded here: the new classes are NOT folded
# into contains_sensitive_content()/check_text() (the refusal set).
# A named read ("read my bank statement") must be ALLOWED, and a
# refusal set cannot tell a named read from an unnamed one. The
# class check is purpose-aware by design: classify_sensitive_content
# names the class, purpose_allows decides, and
# evidence_span_decision returns allow/deny/ask. The Aadhaar/OTP
# refusal set stays purpose-blind — it refuses always.
# ---------------------------------------------------------------------------

# Narrow, high-precision content signals (plan §10c D3): a pattern
# that fires on innocent text is worse than one that misses, because
# a false refusal is visible and a false pass is silent. Card
# numbers are checksum-gated (Luhn), like Aadhaar is Verhoeff-gated:
# a bare digit run that fails the checksum does NOT match.
_BANKING_KEYWORDS = (
    "bank statement", "account balance", "sort code", "routing number",
    "iban", "credit card number", "debit card number",
    "account number",
)
_MEDICAL_KEYWORDS = (
    "prescription", "lab result", "diagnosis", "blood test",
    "medical record", "prescribed",
)
_CARD_RE = _re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")


def luhn_valid(number) -> bool:
    """True when `number` (digits, separators ignored) passes the
    Luhn checksum — the property real card numbers carry."""
    try:
        digits = [int(c) for c in str(number) if c.isdigit()]
    except Exception:  # noqa: BLE001 — unprintable input is not valid
        return False
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def classify_sensitive_content(text) -> str | None:
    """The sensitive-by-default class of `text`, or None.

    "banking" (Luhn-valid card run, or a banking keyword),
    "medical" (a medical keyword). "intimate" has no content signal
    a text classifier can catch honestly (a photo, a journal entry
    in plain prose) — it is covered by the D1 task-need bound, not
    by this classifier, and the plan says so (§10g). No classifier
    catches everything: D1 is the real protection, D3 is a second
    net, not a guarantee."""
    try:
        content = "" if text is None else str(text)
    except Exception:  # noqa: BLE001 — unprintable input is not content
        return None
    for match in _CARD_RE.finditer(content):
        if luhn_valid(match.group(0)):
            return "banking"
    lowered = content.lower()
    if any(k in lowered for k in _BANKING_KEYWORDS):
        return "banking"
    if any(k in lowered for k in _MEDICAL_KEYWORDS):
        return "medical"
    return None


def purpose_allows(need: str | None, target_class: str | None) -> str:
    """D1: does the task's stated need allow reading a target of
    this class? Returns "allow", "ask", or "deny".

    * no sensitive class -> allow (D1 still bounds the read to the
      task's named scope — this function judges the CLASS, not the
      scope; the scope bound lives in the caller);
    * need names the class ("read my bank statement" names banking)
      -> allow;
    * need is unnamed/general and the class is sensitive -> "ask"
      ("This looks like a bank statement — do you want me to read
      it?"), never a silent read and never a silent skip;
    * need names a DIFFERENT class than the target -> "deny" (the
      task asked for X, not this)."""
    if target_class is None:
        return "allow"
    need = (need or "").strip().lower()
    if need == target_class:
        return "allow"
    if need in ("", "general"):
        return "ask"
    return "deny"


# One-task exceptions (D2): the owner can grant a single read of a
# denylisted window by voice ("Yes, read it this once"). Per-task,
# logged by the caller, and NEVER remembered — the grant is consumed
# on first use, and the next identical request asks again.
_ONE_TASK_EXCEPTIONS: set[str] = set()


def grant_one_task_exception(scope: str) -> bool:
    """Grant one read of `scope` (a denylisted process/title, or a
    sensitive class). Returns False on an empty scope."""
    if not isinstance(scope, str):
        return False
    scope = _normalise_title(scope)
    if not scope or len(scope) > 200:
        return False
    _ONE_TASK_EXCEPTIONS.add(scope)
    return True


def consume_one_task_exception(scope: str) -> bool:
    """Consume the one-task exception for `scope`, if one was
    granted. True exactly once per grant."""
    if not isinstance(scope, str):
        return False
    scope = _normalise_title(scope)
    if scope in _ONE_TASK_EXCEPTIONS:
        _ONE_TASK_EXCEPTIONS.discard(scope)
        return True
    return False


def denylisted_foreground_scope() -> str | None:
    """The one-task-exception scope for the current foreground
    window, or None when the foreground is not denylisted (or
    unknown).

    The normalised denylisted process name when the foreground
    process is denylisted (e.g. "1password" for 1Password.exe),
    else the matched denylist title keyword (e.g. "1password"
    for a vault page). The scope names one window, for one read
    — never a standing bypass."""
    proc, title = foreground_info()
    proc_norm = _normalise_process(proc)
    if proc_norm:
        for entry in _denylist_processes():
            if proc_norm == _normalise_process(entry):
                return proc_norm
    lowered = _normalise_title(title)
    if lowered:
        for keyword in _denylist_title_keywords():
            needle = _normalise_title(keyword)
            if needle and needle in lowered:
                return needle
    return None


# The confirm_gate tool name for the one-task ask. A distinct name
# (not a registered tool): it is the ask itself, never a tool the
# brain can call on its own, and it can never gain an always-allow
# (the allowlist shortcut only applies to allowlistable kinds).
_ONE_TASK_ASK_TOOL = "one-time capture"


def request_one_task_exception() -> tuple[bool, str]:
    """Ask the owner by voice for one read of the denylisted
    foreground window, and grant it on an explicit yes.

    NG-2 (audit 5): grant_one_task_exception() had zero production
    callers, so a one-time allow could never be exercised. This is
    the grant half, wired into the voice confirm path
    (confirm_gate.request_confirmation — the same ask the capture
    kinds use): the owner hears which window is being asked about
    and answers yes or no by voice (or in the popup). Only a
    literal yes grants — silence, no, "maybe", an unheard answer,
    a timeout, or no handler all return (False, reason) and
    nothing is read. The grant itself is consumed by the caller's
    retry, exactly once; it is never remembered.

    Returns (True, scope) when the exception was granted, else
    (False, reason). Never raises; a broken gate denies.

    The batched-decision record for this ask is cleared before
    returning, so a yes can never replay: the next identical
    request asks afresh, even inside confirm_gate's 10 s batch
    window (batching is taint-only, so this is belt-and-braces
    for a tainted turn)."""
    scope = denylisted_foreground_scope()
    if scope is None:
        return False, ("no denylisted window in the foreground — "
                       "nothing to grant")
    try:
        from . import confirm_gate

        proc, title = foreground_info()
        display = proc or title or scope
        approved = bool(confirm_gate.request_confirmation(
            _ONE_TASK_ASK_TOOL,
            {"window": str(display), "scope": scope}))
    except Exception:  # noqa: BLE001 — a broken gate denies
        approved = False
    try:
        from . import confirm_gate as _cg

        _cg.clear_batch_for_kind(_ONE_TASK_ASK_TOOL)
    except Exception:  # noqa: BLE001 — the clear is hygiene only
        pass
    if not approved:
        return False, ("one-time capture declined — the denylisted "
                       "window was not read")
    if grant_one_task_exception(scope):
        return True, scope
    return False, "one-time capture could not be granted"


def _consume_matching_exception() -> str | None:
    """Consume the one-task exception matching the current
    foreground, if one was granted. Returns the matched scope,
    else None.

    The granted scope is matched loosely (substring either way)
    because the foreground probe reports "1Password.exe" while
    the owner granted "1password"."""
    fg = foreground_info() or (None, None)
    fg_strings = [str(s or "").lower() for s in fg if s]
    for granted in list(_ONE_TASK_EXCEPTIONS):
        if any(granted in s or s in granted for s in fg_strings if s):
            _ONE_TASK_EXCEPTIONS.discard(granted)
            return granted
    return None


def evidence_span_decision(source: str, text=None,
                           need: str | None = None) -> tuple[str, str]:
    """Three-way decision for one capture-derived span:
    ("allow"|"deny"|"ask", reason).

    Order: (1) a one-task exception for the denylisted scope is
    consumed and allows exactly once; (2) the denylist floor — a
    denylisted foreground or an Aadhaar/OTP span denies, always;
    (3) the purpose ring — a sensitive-by-default class the task did
    not name asks; a class the task named allows; (4) the existing
    approval rules for opt-in capture kinds. "ask" is not a silent
    read and not a silent skip: the caller asks the user by voice.
    Never raises; a broken gate denies."""
    try:
        source_key = str(source or "").strip().lower()
        if source_key not in _SPAN_SOURCE_TO_KIND:
            return "deny", (f"capture-derived span refused — unknown "
                            f"evidence source {source_key!r}.")
        blocked = foreground_capture_block()
        if blocked is not None:
            # NG-2: the Aadhaar/OTP refusal set is purpose-blind
            # and refuses ALWAYS — a one-task exception opens the
            # denylisted WINDOW, never those content classes. The
            # content check therefore runs BEFORE the exception can
            # allow. A matching grant is spent on the refused
            # attempt, so it cannot linger into a later silent
            # allow: the next read asks again.
            content_block = content_capture_block(text)
            if content_block is not None:
                _consume_matching_exception()
                return "deny", content_block
            # D2: a one-task exception grants exactly one read.
            if _consume_matching_exception() is not None:
                return "allow", ("one-task exception granted by "
                                 "the owner for this read only")
            return "deny", blocked
        content_block = content_capture_block(text)
        if content_block is not None:
            return "deny", content_block
        target_class = classify_sensitive_content(text)
        verdict = purpose_allows(need, target_class)
        if verdict == "deny":
            return "deny", (f"capture-derived span refused — the task "
                            f"asked for {need!r}, not {target_class} "
                            f"content. Read only what the task named.")
        if verdict == "ask":
            return "ask", (f"This looks like {target_class} content — "
                           f"do you want me to read it? The task did "
                           f"not name it, so I have not read it.")
        kind = _SPAN_SOURCE_TO_KIND[source_key]
        if kind is None:
            return "allow", ""
        if capture_policy() == "pre-allowed":
            return "allow", ""
        if is_capture_approved(kind):
            return "allow", ""
        label = _CAPTURE_KIND_LABELS.get(kind, kind)
        return "deny", (f"capture-derived span refused — no session "
                        f"approval for {label} capture, so nothing "
                        f"from this capture was emitted.")
    except Exception:  # noqa: BLE001 — a broken gate denies
        return "deny", "capture-derived span refused — guard error."


# ---------------------------------------------------------------------------
# (e) Evidence-span gate — v5.56 (Wave 2, Stream G)
# ---------------------------------------------------------------------------
# Source -> capture kind needing a session approval, or None for
# Tier-0 observe sources (denylist + content only, no approval
# re-check — consistent with the v5.48 Tier-0 screenshot look).
# "screenshot_save" maps to its approval because a saved screenshot
# was opt-in at save time; the span gate re-checks that approval
# non-interactively rather than asking again.

_SPAN_SOURCE_TO_KIND = {
    "screen_watch": None,
    "screenshot": None,
    "screenshot_save": "screenshot_save",
    "camera": "camera",
    "microphone": "microphone",
    "occluded_screenshot": "occluded_screenshot",
    "activity_stream": "activity_stream",
}

# New opt-in kinds for future capture surfaces (PC-S2 occluded
# capture, CA-1 activity stream). Additive only: existing kinds and
# their labels/tools are untouched.
_CAPTURE_KIND_LABELS["occluded_screenshot"] = "Occluded-window screenshot"
_CAPTURE_KIND_LABELS["activity_stream"] = "Activity stream"
_CAPTURE_KIND_TOOLS["occluded_screenshot"] = (
    "occluded-window capture (occluded screenshot)")
_CAPTURE_KIND_TOOLS["activity_stream"] = (
    "activity stream capture (activity stream)")


def evidence_span_allowed(source: str, text=None,
                          need: str | None = None) -> tuple[bool, str]:
    """(allowed, reason) for emitting one capture-derived span.

    Phase 19 item 10: this now delegates to evidence_span_decision
    (allow/deny/ask). "ask" is returned as (False, reason) — the
    caller drops the span and asks the user by voice, using the
    reason as the question. The old contract (a bool) is unchanged
    for existing callers: an ask is not a silent read.
    Order is fixed and prompt-free (this function NEVER asks the
    human — a span emitter must not block the pipeline on a prompt):
      1. one-task exception (consumed, allows once);
      2. foreground denylist (a) — a denylisted foreground refuses
         regardless of approvals;
      3. sensitive-content denylist (d) on the span text;
      4. the purpose ring — a sensitive-by-default class the task
         did not name asks instead of reading;
      5. for opt-in capture kinds, the session must ALREADY hold an
         approval for that kind (recorded by ensure_capture_allowed
         when the capture itself was allowed); "pre-allowed" policy
         passes step 5 without approvals. A missing approval denies
         — the span is dropped, and the surface must re-allow the
         capture itself, not the span.
    Unknown sources deny fail-closed. Never raises.
    """
    decision, reason = evidence_span_decision(source, text, need=need)
    return (decision == "allow"), reason


def gate_evidence_span(span: dict, need: str | None = None) -> tuple[dict | None, str | None]:
    """Gate one capture-derived span dict before emission.

    `span` carries "source" plus its text under any key — every
    string value in the span dict is screened (Tier 4: only
    "text"/"content"/"summary" used to be screened, so sensitive
    content under another key, e.g. "detail"/"body"/"value",
    passed with the content check never running). `need` is the
    task's stated need (Phase 19 item 10) — a span whose sensitive
    class the task did not name is refused with an ask-the-user
    reason, not read. Returns (span, None) when allowed, (None,
    reason) when denied — the caller drops the span and may record
    only a "blocked-sensitive" counter, never the span text. A
    non-dict span is denied fail-closed. Never raises.
    """
    try:
        if not isinstance(span, dict):
            return None, (
                "capture-derived span refused — span is not an object.")
        source = span.get("source")
        text = None
        parts = [v for v in span.values() if isinstance(v, str)
                 and v.strip()]
        if parts:
            text = "\n".join(parts)
        allowed, reason = evidence_span_allowed(source, text, need=need)
        if allowed:
            return span, None
        return None, reason
    except Exception:  # noqa: BLE001 — a broken gate denies
        return None, "capture-derived span refused — guard error."
