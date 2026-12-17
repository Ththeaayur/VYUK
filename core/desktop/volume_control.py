"""B-D4 (2026-11-09) volume / mixer control — the ONE dict-returning
wrapper a driver calls for volume actions.

THE GAP (proved first, file/line evidence)
------------------------------------------
Master volume and per-app volume ALREADY exist in the tree as
human-string tools, and B-D4 builds only the remainder:

* Master: ``set_volume_level`` — core/desktop/
  control_plus_volume_network.py:33 (pycaw endpoint, read-back,
  clamp disclosed) — tool at core/desktop/control_plus.py:223.
* Per-app: ``app_volume`` — core/skills_media_audio.py:204 (name
  match, set with read-back) — tool at core/skills_media.py:254.
* Microphone: ``set_microphone_mute`` — core/skills_media_audio.py:160.

What does NOT exist, and is the remainder this module builds:

1. NO dict-returning wrapper a driver can call. The existing
   functions return human sentences ("Per-app volume set —
   chrome.exe: volume 40%."); a driver cannot tell success from
   failure without parsing prose. Every function here returns a
   dict with ok / volume / muted / reason.
2. NO session identity. ``app_volume`` matches by process-name
   SUBSTRING (``needle in stem``, skills_media_audio.py:232-236)
   and then changes EVERY match (the ``for session in matches``
   loop at :247) — two chrome.exe sessions, or two apps sharing
   a stem, are changed together, silently. Its list shows no
   process id, so nothing can disambiguate. Here a session is
   (process id + session index); a name is a search hint only,
   and an ambiguous name REFUSES, listing candidates.
3. NO read-back COMPARISON in ``app_volume``. It reports the
   actual level but never flags a mismatch as failure — asked
   40%, reads back 80%, it still says "Per-app volume set —
   ...: volume 80%." Here a mismatch IS the failure.
4. NO ambiguous-name refusal anywhere in the tree.

The existing tools are NOT changed by this batch (their
behaviour is theirs; a rewire is a separate decision for the
parent). This wrapper is the new driver surface; the tools keep
working as they are. Fix 1's music single-source guard decides
WHICH source plays; this wrapper decides HOW LOUD — the
boundary is: this module never starts, stops, or picks a track.

LOPHOLE FAMILY — "a volume command that changes the wrong sound"
-----------------------------------------------------------------
* A name that matches two apps changes the wrong one (or both).
* A session that dies between list and set reports success.
* A set the device refuses (or half-applies) reports success.
* Master and app volumes crossed (a master call mutes an app).
* An out-of-range value passed through (or silently clamped).
* A no-match app silently does nothing.
* A mute that doesn't stick reports muted.

ONE design closes the class: every volume action goes through
this module; a session is identified by (pid + session index),
never by name alone; every set reads the value back and compares
it to what was asked (a mismatch is an honest failure, never a
success claim); master and app are SEPARATE functions on
SEPARATE backend methods that never share a code path; an
out-of-range level is REFUSED with the reason, never clamped;
a no-match, dead, or ambiguous session returns an honest
failure, never a silent no-op.

Rejected alternatives (recorded):
* Process-name-only identity — two apps share a name; the wrong
  one changes. (What the existing ``app_volume`` tool does.)
* Fire-and-forget sets — no read-back means a failed set
  reports success. (What ``adjust_volume``'s media keys do.)
* Silent clamping — a 150% request quietly becomes 100%.
  (``set_volume_level`` clamps but DISCLOSES it; this wrapper
  refuses instead, so a driver never has to guess.)
* One call for master-or-app — a master call that sometimes
  means an app is a confusion waiting to happen.
* Silent no-match — the user asked for an app that isn't
  playing; say so, with the apps that ARE playing.

DEPENDENCY (no new one — pycaw is already declared)
---------------------------------------------------
pycaw is a declared Windows-only dependency already:
requirements.txt:54 (``pycaw>=20230407; sys_platform ==
'win32'``) and THIRD_PARTY_LICENSES.md:58 (MIT, read from the
20260927 PyPI wheel, 2026-10-24; lock pin still owed from the
Windows build machine). Its transitive deps are comtypes
(requirements.txt:60, THIRD_PARTY:40, MIT) and psutil
(requirements.txt:40, lock 7.2.2, THIRD_PARTY:54, BSD-3) —
both already declared; no GPL anywhere in the set. Weight,
measured 2026-11-09 from the PyPI wheels (pycaw is not
installed in either Linux interpreter — Windows-only marker):
pycaw 20260927 wheel 28,463 B / 156 KB unpacked; comtypes 1.4.17
wheel 298,743 B / 1.4 MB unpacked; psutil already in the tree.
Total new weight on Windows ≈ 1.6 MB — no weight concern, and
nothing new to declare.

The engine is pycaw itself (real Core Audio sessions), never a
home-grown ctypes WASAPI wrapper. On macOS the engine is
CoreAudio (``core/platform/_macos_audio.py`` — master volume
only, D-MAC-9). On any other non-Windows system, or when the
engine is absent, every call degrades honestly to
engine_unavailable — the Linux lab runs the logic against an
injected fake backend (see the backend protocol below); the
real-Windows leg (real volumes moving on his machine) is a
field leg, owed, not this batch.

BACKEND PROTOCOL (what a backend must provide)
----------------------------------------------
A backend is any object with these methods; the real one is
``_PycawBackend`` on Windows (pycaw, lazy-imported) and
``CoreAudioBackend`` on macOS (``core/platform/_macos_audio.py``,
CoreAudio via pyobjc — Mac Phase 6, Group A; D-MAC-9 master-only,
so its ``sessions()`` is ``[]`` and its session methods raise).
The ``sessions()`` list is the per-app surface; on macOS there
is none, and the wrapper routes per-app requests to the master
(see ``set_app_volume``) instead of pretending a session exists.

* ``sessions()`` -> list of dicts, one per session that has a
  volume interface: {"key": opaque handle, "pid": int,
  "name": str, "volume": float 0.0-1.0, "muted": bool,
  "state": str ("active"/"inactive"/"expired"/...)}.
* ``session_volume(key)`` -> float 0.0-1.0 (read-back).
* ``session_muted(key)`` -> bool (read-back).
* ``set_session_volume(key, fraction)`` -> None.
* ``set_session_mute(key, muted)`` -> None.
* ``master()`` -> {"volume": float 0.0-1.0, "muted": bool}.
* ``set_master_volume(fraction)`` -> None.
* ``set_master_mute(muted)`` -> None.

A backend raises ``SessionDead`` when the session it is asked
about no longer exists; any other backend failure propagates
as the exception it is, and the wrapper turns it into an
honest failure dict — never a success claim.

Public functions take an optional ``backend`` (None = the real
pycaw backend). An explicitly injected backend IS the engine
under test, so the platform/pycaw availability check is skipped
for it — the suite and the prover run the logic on the fake
while the real backend is honestly unavailable on this machine.
"""

from __future__ import annotations

import sys

SUPPORTED = ("app", "master")

# A set that lands within one point of the request counts as
# landed (pycaw scalars are floats; the public API is integer
# percent). Anything further off is a mismatch, i.e. a failure.
_READBACK_TOLERANCE_PCT = 1


class _EngineUnavailable(Exception):
    """pycaw (or Windows) is not available for real volume work."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class SessionDead(Exception):
    """The audio session a call targeted no longer exists.

    Raised by a backend that KNOWS the session died (the fake
    backend raises it explicitly; the real pycaw backend
    surfaces the COM failure verbatim instead — see
    ``_PycawBackend``).
    """


# ----------------------------------------------------------------
# Engine availability (real backend only)
# ----------------------------------------------------------------

def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _is_darwin() -> bool:
    return sys.platform == "darwin"


# Mac Phase 6, Group A (D-MAC-9): per-app volume is master-only
# on macOS — there is no public API matching pycaw sessions —
# so a per-app request changes the master volume, and the
# user is told so ONCE per session (this flag), never per call.
# The flag resets per process start (module state); tests reset
# it directly. It is consumed only when the note is actually
# attached to a returned result — a failed call does not spend
# it, so the next attempt still says it.
_MAC_MASTER_ONLY_TOLD = False

_MAC_MASTER_ONLY_NOTE = (
    "On this Mac, volume is master-only: macOS has no per-app "
    "volume control.")


def _mac_master_only_note() -> str:
    """The D-MAC-9 sentence, once per process: the note on the
    first call, "" afterwards. Shared by the wrapper's darwin
    per-app path and the app_volume tool's darwin read/list
    paths, so the user hears it exactly once however they ask.
    """
    global _MAC_MASTER_ONLY_TOLD
    if _MAC_MASTER_ONLY_TOLD:
        return ""
    _MAC_MASTER_ONLY_TOLD = True
    return _MAC_MASTER_ONLY_NOTE


def _real_backend():
    """The real backend, or raise _EngineUnavailable naming what
    is missing. pycaw / CoreAudio are imported lazily, here —
    importing THIS module never touches either (the sympy
    pattern)."""
    if _is_darwin():
        # Mac Phase 6, Group A: CoreAudio master volume via
        # pyobjc (core/platform/_macos_audio.py). A missing
        # framework is the same honest unavailability pycaw
        # reports on Windows.
        try:
            from ..platform import _macos_audio
        except ImportError as e:
            raise _EngineUnavailable(
                "CoreAudio is not available in this build of "
                "VYUK — the macOS audio part didn't make it "
                f"into the package ({e})"
            ) from e
        try:
            return _macos_audio.CoreAudioBackend()
        except _macos_audio.CoreAudioUnavailable as e:
            raise _EngineUnavailable(e.detail) from e
    if not _is_windows():
        raise _EngineUnavailable(
            "volume control needs Windows audio endpoints (pycaw) — "
            "this system is not Windows")
    try:
        import pycaw  # noqa: F401 — the import IS the probe
    except ImportError as e:
        raise _EngineUnavailable(
            "pycaw is not available in this build of VYUK — "
            f"the volume part didn't make it into the package ({e})"
        ) from e
    return _PycawBackend()


def engine_available() -> bool:
    """True when the real backend can be built (Windows + pycaw
    importable, macOS + CoreAudio importable). False on the Linux
    lab — and that is an honest answer, not a skip."""
    try:
        _real_backend()
    except _EngineUnavailable:
        return False
    return True


def engine_status() -> dict:
    """Honest engine report: {"available", "backend", "error"}.
    "backend" is "pycaw" on Windows, "coreaudio" on macOS."""
    try:
        be = _real_backend()
    except _EngineUnavailable as e:
        return {"available": False, "backend": None,
                "error": e.detail}
    return {"available": True,
            "backend": getattr(be, "name", "pycaw"), "error": None}


# ----------------------------------------------------------------
# The real backend — pycaw, and nothing else
# ----------------------------------------------------------------

class _PycawBackend:
    """Core Audio sessions + the master endpoint, via pycaw.

    Master and app go through SEPARATE pycaw calls that never
    share a code path: the master endpoint comes from
    AudioUtilities.GetSpeakers(); app sessions come from
    AudioUtilities.GetAllSessions(). (The existing
    ``set_volume_level`` tool keeps its own endpoint seam in
    core/desktop/control_plus_volume_network.py; this backend
    carries its own so the driver surface is self-contained —
    the tool path is untouched.)
    """

    name = "pycaw"

    def sessions(self) -> list:
        from pycaw.pycaw import AudioUtilities

        out = []
        for session in AudioUtilities.GetAllSessions():
            vol = getattr(session, "SimpleAudioVolume", None)
            if vol is None:
                continue
            process = getattr(session, "Process", None)
            pid = None
            name = "System sounds"
            if process is not None:
                try:
                    pid = int(process.pid)
                except Exception:  # noqa: BLE001
                    pid = None
                try:
                    name = process.name()
                except Exception:  # noqa: BLE001
                    name = "Unknown app"
            try:
                state = str(session.State)
            except Exception:  # noqa: BLE001
                state = "unknown"
            # Tier 5 L32(a): guard each session's volume read —
            # the old code guarded pid/name/state but not the
            # volume, so one dead COM session raised and
            # list_sessions reported failure with zero sessions.
            try:
                volume = float(vol.GetMasterVolume())
                muted = bool(vol.GetMute())
            except Exception:  # noqa: BLE001 — a dead session is skipped, not fatal
                continue
            out.append({
                "key": session,
                "pid": pid,
                "name": name,
                "volume": volume,
                "muted": muted,
                "state": state,
            })
        return out

    @staticmethod
    def _session_volume(session) -> float:
        return float(session.SimpleAudioVolume.GetMasterVolume())

    def session_volume(self, key) -> float:
        return self._session_volume(key)

    def session_muted(self, key) -> bool:
        return bool(key.SimpleAudioVolume.GetMute())

    def set_session_volume(self, key, fraction: float) -> None:
        key.SimpleAudioVolume.SetMasterVolume(float(fraction), None)

    def set_session_mute(self, key, muted: bool) -> None:
        key.SimpleAudioVolume.SetMute(1 if muted else 0, None)

    @staticmethod
    def _master_endpoint():
        from ctypes import POINTER, cast

        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

        devices = AudioUtilities.GetSpeakers()
        interface = devices.Activate(
            IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
        return cast(interface, POINTER(IAudioEndpointVolume))

    def master(self) -> dict:
        endpoint = self._master_endpoint()
        return {
            "volume": float(endpoint.GetMasterVolumeLevelScalar()),
            "muted": bool(endpoint.GetMute()),
        }

    def set_master_volume(self, fraction: float) -> None:
        endpoint = self._master_endpoint()
        endpoint.SetMasterVolumeLevelScalar(float(fraction), None)

    def set_master_mute(self, muted: bool) -> None:
        endpoint = self._master_endpoint()
        endpoint.SetMute(1 if muted else 0, None)


# ----------------------------------------------------------------
# Shared helpers
# ----------------------------------------------------------------

def _backend_or_real(backend):
    """An injected backend is used as-is; None builds the real
    one (and raises _EngineUnavailable when it cannot)."""
    if backend is not None:
        return backend
    return _real_backend()


def _validate_level(level):
    """A level must be a whole number 0-100. Anything else is
    REFUSED with the reason — never clamped, never coerced.
    (Booleans are ints in Python; True/False are refused too.)"""
    if isinstance(level, bool) or not isinstance(level, int):
        return None, (
            "Volume level must be a whole number between 0 and 100 "
            f"(got {level!r}).")
    if not 0 <= level <= 100:
        return None, (
            "Volume level must be between 0 and 100 "
            f"(got {level}).")
    return level, None


def _pct(fraction: float) -> int:
    """A 0.0-1.0 scalar as integer percent."""
    return int(round(float(fraction) * 100))


def _pct_checked(fraction):
    if isinstance(fraction, bool) or not isinstance(fraction, (int, float)):
        return None
    value = float(fraction)
    if value != value or value in (float("inf"), float("-inf")):
        return None
    if not 0.0 <= value <= 1.0:
        return None
    return int(round(value * 100))


def _muted_checked(muted):
    if isinstance(muted, bool):
        return muted
    if isinstance(muted, int) and muted in (0, 1):
        return bool(muted)
    return None


def _stem(name: str) -> str:
    """'chrome.exe' -> 'chrome'; 'System sounds' unchanged."""
    lowered = (name or "").strip().lower()
    return lowered[:-4] if lowered.endswith(".exe") else lowered


def _name_matches(needle: str, name: str) -> bool:
    """The same matching the existing app_volume tool uses
    (exact name, stem, or substring of the stem) — so a driver
    that learned names from that tool keeps working. A name is
    a SEARCH HINT: it never identifies a session on its own."""
    needle = (needle or "").strip().lower()
    label = (name or "").strip().lower()
    stem = _stem(name)
    return needle == label or needle == stem or needle in stem


def _resolve(sessions: list, pid, name, session_index):
    """Pick ONE session from a listing, or return (None, reason).

    Identity is (pid + session index). A name alone is a hint:
    zero matches is a no-match failure, more than one is an
    ambiguous failure listing the candidates — never a silent
    pick of the first, never a change to all of them.
    ``session_index`` is the position among THAT pid's sessions
    in this listing (None = not specified); it is only stable
    within one list-then-set step, which is how a driver uses
    it — list, pick, set, immediately.
    """
    if pid is None and (name is None or not str(name).strip()):
        return None, ("Name one app or give a process id — "
                      "a volume change needs a session to target.")
    if pid is not None:
        if isinstance(pid, bool):
            return None, f"Process id must be a whole number (got {pid!r})."
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            return None, f"Process id must be a whole number (got {pid!r})."
        candidates = [s for s in sessions if s.get("pid") == pid]
        if name is not None and str(name).strip():
            named = [s for s in candidates
                     if _name_matches(str(name), s.get("name", ""))]
            if not named:
                return None, (
                    f"No audio session for process {pid} matches "
                    f"'{name}' — the process id and the name disagree.")
            candidates = named
        if not candidates:
            return None, (
                f"No app with process id {pid} is running with sound.")
        if len(candidates) == 1:
            return candidates[0], None
        if session_index is None:
            lines = ", ".join(
                f"{c.get('name')} (session {i}, "
                f"{_pct_checked(c.get('volume'))}%, "
                f"{'muted' if c.get('muted') else 'live'})"
                for i, c in enumerate(candidates))
            return None, (
                f"Process {pid} has {len(candidates)} audio sessions — "
                f"say which one by session number: {lines}.")
        try:
            idx = int(session_index)
        except (TypeError, ValueError):
            return None, (
                f"Session number must be a whole number "
                f"(got {session_index!r}).")
        if isinstance(session_index, bool) or not 0 <= idx < len(candidates):
            return None, (
                f"Process {pid} has {len(candidates)} audio session(s) — "
                f"session number {session_index} does not exist.")
        return candidates[idx], None
    # Name only.
    matches = [s for s in sessions
               if _name_matches(str(name), s.get("name", ""))]
    if not matches:
        running = ", ".join(sorted({str(s.get("name")) for s in sessions}))
        return None, (
            f"No app matching '{name}' is running with sound. "
            f"Apps with audio right now: {running}.")
    if len(matches) == 1:
        return matches[0], None
    lines = ", ".join(
        f"{s.get('name')} (pid {s.get('pid')}, "
        f"{_pct_checked(s.get('volume'))}%, "
        f"{'muted' if s.get('muted') else 'live'})"
        for s in matches)
    return None, (
        f"'{name}' matches {len(matches)} apps with sound — "
        f"say which one by process id: {lines}.")


def _session_public(entry: dict, index: int) -> dict:
    """One listing entry as the driver sees it: pid, name,
    volume, muted, state, and the session index within its pid."""
    return {
        "pid": entry.get("pid"),
        "name": entry.get("name"),
        "volume": _pct_checked(entry.get("volume")),
        "muted": _muted_checked(entry.get("muted")),
        "state": entry.get("state", "unknown"),
        "session": index,
    }


# ----------------------------------------------------------------
# App sessions
# ----------------------------------------------------------------

def list_sessions(backend=None) -> dict:
    """Every app that can make sound, with its process id.

    Returns {"ok", "sessions": [{pid, name, volume, muted,
    state, session}], "reason"}. ``session`` is the index of
    the session among its pid's sessions in THIS listing — the
    handle a set call uses together with the pid.

    Mac Phase 6, Group A (D-MAC-9): macOS has no per-app audio
    sessions to list, so on darwin (real backend only — an
    injected backend is the engine under test, as everywhere)
    this refuses honestly, naming the master volume when it
    can be read. The app_volume tool does not call this on
    darwin; it reports the master volume directly.
    """
    if backend is None and _is_darwin():
        try:
            be = _real_backend()
            current = be.master()
        except _EngineUnavailable as e:
            return {"ok": False, "sessions": [],
                    "reason": e.detail}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "sessions": [],
                    "reason": "macOS has no per-app audio sessions, "
                              "so apps can't be listed by volume — "
                              "and the master volume could not be "
                              f"read either: {e}"}
        level = _pct_checked(current.get("volume")) \
            if isinstance(current, dict) else None
        muted = _muted_checked(current.get("muted")) \
            if isinstance(current, dict) else None
        if level is None or muted is None:
            return {"ok": False, "sessions": [],
                    "reason": "macOS has no per-app audio sessions, "
                              "so apps can't be listed by volume - "
                              "and the master volume could not be "
                              "read either."}
        state = "muted" if muted else f"{level}%"
        return {"ok": False, "sessions": [],
                "reason": "macOS has no per-app audio sessions, so "
                          "apps can't be listed by volume — the "
                          f"master volume is {state}."}
    try:
        be = _backend_or_real(backend)
        raw = be.sessions()
    except _EngineUnavailable as e:
        return {"ok": False, "sessions": [], "reason": e.detail}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "sessions": [],
                "reason": f"Could not read the running audio sessions: {e}"}
    per_pid: dict = {}
    sessions = []
    for entry in raw:
        if not isinstance(entry, dict):
            return {"ok": False, "sessions": [],
                    "reason": "An audio session could not be read."}
        public = _session_public(entry, per_pid.get(entry.get("pid"), 0))
        if public["volume"] is None or public["muted"] is None:
            return {"ok": False, "sessions": [],
                    "reason": f"{entry.get('name') or 'An app'} has an "
                              "unreadable volume or mute state, so "
                              "the session list cannot be trusted."}
        per_pid[entry.get("pid")] = public["session"] + 1
        sessions.append(public)
    return {"ok": True, "sessions": sessions, "reason": ""}


def _set_app_volume_via_master(*, pid, name, level, mute) -> dict:
    """The darwin leg of ``set_app_volume`` (Mac Phase 6, Group A;
    D-MAC-9): macOS has no per-app sessions, so the requested
    level/mute is applied to the MASTER volume instead. The set
    reuses the wrapper's own master functions (same validation
    already done by the caller, same read-back comparison), and
    the D-MAC-9 note rides ``reason`` on the first successful
    call only — a failed call does not spend it. A request with
    neither a pid nor a name still refuses: the wrapper's
    identity contract (a change needs a session to target)
    holds on macOS too, and the tool never calls this without
    one (list mode intercepts it)."""
    if pid is None and (name is None or not str(name).strip()):
        return {"ok": False, "pid": pid, "name": name, "volume": None,
                "muted": None,
                "reason": "Name one app or give a process id — "
                          "a volume change needs a session to target."}
    try:
        be = _real_backend()
    except _EngineUnavailable as e:
        return {"ok": False, "pid": pid, "name": name, "volume": None,
                "muted": None, "reason": e.detail}
    now_level = now_muted = None
    if level is not None:
        result = set_master_volume(level, backend=be)
        if not result["ok"]:
            return {"ok": False, "pid": pid, "name": name,
                    "volume": result["volume"],
                    "muted": result["muted"],
                    "reason": result["reason"]}
        now_level, now_muted = result["volume"], result["muted"]
    if mute is not None:
        result = master_mute(mute, backend=be)
        if not result["ok"]:
            return {"ok": False, "pid": pid, "name": name,
                    "volume": result["volume"],
                    "muted": result["muted"],
                    "reason": result["reason"]}
        now_level, now_muted = result["volume"], result["muted"]
    return {"ok": True, "pid": pid, "name": name, "volume": now_level,
            "muted": now_muted, "reason": _mac_master_only_note()}


def set_app_volume(*, pid=None, name=None, session=None, level=None,
                   mute=None, backend=None, expected_volume=None,
                   expected_muted=None) -> dict:
    """Set ONE app's volume and/or mute, by session identity.

    Identity is (pid + session index from ``list_sessions``);
    a name alone is a hint that must resolve to exactly one
    session. ``level`` is integer percent 0-100 (refused
    outside it, never clamped); ``mute`` is a bool. At least
    one of level/mute is required. The set is READ BACK and
    compared: a mismatch is an honest failure naming what was
    asked and what the app reads back. A session that died
    between list and set fails honestly — nothing is claimed
    changed that did not change.

    Tier 5 L32(b): a session index is stable only within one
    listing — set_app_volume re-lists, so an index can address
    a DIFFERENT session of the same pid if the set changed
    between list and set, and the read-back then "confirmed" a
    change to the wrong session. Two mitigations: (1) a driver
    that lists first can pass ``expected_volume`` /
    ``expected_muted`` (what its listing showed for that
    session) and the set refuses on mismatch instead of
    changing the wrong session; (2) the result always reports
    the session's volume/mute BEFORE the change
    (``previous_volume`` / ``previous_muted``), so a
    wrong-session pick is visible, not silently confirmed.

    Mac Phase 6, Group A (D-MAC-9): on macOS there are no
    per-app sessions, so a call with the real backend (no
    injected backend) applies the level/mute to the MASTER
    volume instead, and ``reason`` carries the master-only note
    on the first successful call per session ("" afterwards).
    An injected backend is the engine under test, so this
    branch never runs for it.

    Returns {"ok", "pid", "name", "volume" (actual read-back),
    "muted" (actual read-back), "previous_volume",
    "previous_muted", "reason"}.
    """
    if level is None and mute is None:
        return {"ok": False, "pid": pid, "name": name, "volume": None,
                "muted": None,
                "reason": "Nothing to change — give a level (0-100) "
                          "and/or a mute state."}
    wanted_level, err = (None, None)
    if level is not None:
        wanted_level, err = _validate_level(level)
        if err:
            return {"ok": False, "pid": pid, "name": name,
                    "volume": None, "muted": None, "reason": err}
    if mute is not None and not isinstance(mute, bool):
        return {"ok": False, "pid": pid, "name": name, "volume": None,
                "muted": None,
                "reason": f"Mute must be true or false (got {mute!r})."}
    if backend is None and _is_darwin():
        # Mac Phase 6, Group A (D-MAC-9): no per-app sessions
        # exist to resolve, so a per-app request changes the
        # MASTER volume instead — and says so once per session
        # (the note rides "reason" on the first successful call
        # only; a failed call does not spend it). An injected
        # backend is the engine under test, so this branch never
        # runs for it — the fake-backend suites keep the
        # session-identity behaviour byte-identical.
        return _set_app_volume_via_master(
            pid=pid, name=name, level=wanted_level, mute=mute)
    try:
        be = _backend_or_real(backend)
        raw = be.sessions()
    except _EngineUnavailable as e:
        return {"ok": False, "pid": pid, "name": name, "volume": None,
                "muted": None, "reason": e.detail}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "pid": pid, "name": name, "volume": None,
                "muted": None,
                "reason": f"Could not read the running audio sessions: {e}"}
    target, err = _resolve(raw, pid, name, session)
    if err:
        return {"ok": False, "pid": pid, "name": name, "volume": None,
                "muted": None, "reason": err}
    # Tier 5 L32(b): when the driver passes what its listing
    # showed for this session, refuse on mismatch — the session
    # set may have changed between list and set, and the index
    # may now address a different session of the same pid.
    if expected_volume is not None:
        try:
            expected_pct = int(expected_volume)
        except (TypeError, ValueError):
            expected_pct = None
        if (expected_pct is not None
                and _pct_checked(target.get("volume")) != expected_pct):
            return {"ok": False, "pid": target.get("pid"),
                    "name": target.get("name"), "volume": None,
                    "muted": None,
                    "reason": f"{target.get('name')} (pid "
                              f"{target.get('pid')}) now reads "
                              f"{_pct_checked(target.get('volume'))}%, not the "
                              f"expected {expected_pct}% — the audio "
                              "sessions changed since the listing, so "
                              "nothing was changed. List again and retry."}
    if expected_muted is not None:
        if bool(target.get("muted")) != bool(expected_muted):
            return {"ok": False, "pid": target.get("pid"),
                    "name": target.get("name"), "volume": None,
                    "muted": None,
                    "reason": f"{target.get('name')} (pid "
                              f"{target.get('pid')}) is now "
                              f"{'muted' if target.get('muted') else 'live'}, "
                              "not as listed — the audio sessions "
                              "changed since the listing, so nothing "
                              "was changed. List again and retry."}
    key = target["key"]
    # Tier 5 L32(b): the pre-change read-back, reported in the
    # result so a wrong-session pick is visible.
    try:
        prev_level = _pct_checked(be.session_volume(key))
        prev_muted = _muted_checked(be.session_muted(key))
    except Exception:
        prev_level = _pct_checked(target.get("volume"))
        prev_muted = _muted_checked(target.get("muted"))
    try:
        if wanted_level is not None:
            be.set_session_volume(key, wanted_level / 100.0)
        if mute is not None:
            be.set_session_mute(key, mute)
        now_level = _pct_checked(be.session_volume(key))
        now_muted = _muted_checked(be.session_muted(key))
    except SessionDead:
        return {"ok": False, "pid": target.get("pid"),
                "name": target.get("name"), "volume": None,
                "muted": None,
                "reason": f"{target.get('name')} (pid {target.get('pid')}) "
                          "stopped making sound before the change "
                          "could be confirmed."}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "pid": target.get("pid"),
                "name": target.get("name"), "volume": None,
                "muted": None,
                "reason": f"Could not change {target.get('name')}'s "
                          f"volume: {e}"}
    if now_level is None or now_muted is None:
        return {"ok": False, "pid": target.get("pid"),
                "name": target.get("name"), "volume": now_level,
                "muted": now_muted,
                "previous_volume": prev_level,
                "previous_muted": prev_muted,
                "reason": f"{target.get('name')}'s volume or mute "
                          "state could not be read back, so the "
                          "change is not confirmed."}
    if wanted_level is not None and abs(now_level - wanted_level) > _READBACK_TOLERANCE_PCT:
        return {"ok": False, "pid": target.get("pid"),
                "name": target.get("name"), "volume": now_level,
                "muted": now_muted,
                "previous_volume": prev_level,
                "previous_muted": prev_muted,
                "reason": f"Asked for {wanted_level}% but "
                          f"{target.get('name')} reads back "
                          f"{now_level}% — the change did not land."}
    if mute is not None and now_muted != mute:
        return {"ok": False, "pid": target.get("pid"),
                "name": target.get("name"), "volume": now_level,
                "muted": now_muted,
                "previous_volume": prev_level,
                "previous_muted": prev_muted,
                "reason": f"Asked for {'muted' if mute else 'unmuted'} "
                          f"but {target.get('name')} reads back "
                          f"{'muted' if now_muted else 'unmuted'} — "
                          "the change did not land."}
    return {"ok": True, "pid": target.get("pid"),
            "name": target.get("name"), "volume": now_level,
            "muted": now_muted, "previous_volume": prev_level,
            "previous_muted": prev_muted, "reason": ""}


def app_mute(*, pid=None, name=None, session=None, mute, backend=None) -> dict:
    """Mute / unmute ONE app, by session identity. A thin
    convenience over ``set_app_volume`` — same identity, same
    read-back comparison, same honest failures."""
    return set_app_volume(pid=pid, name=name, session=session,
                          level=None, mute=mute, backend=backend)


# ----------------------------------------------------------------
# Master volume — a SEPARATE path that never touches sessions
# ----------------------------------------------------------------

def master_volume(backend=None) -> dict:
    """The master (speaker) volume and mute state.

    Returns {"ok", "volume", "muted", "reason"}. This reads the
    endpoint only — it never lists or touches app sessions.
    """
    try:
        be = _backend_or_real(backend)
        current = be.master()
    except _EngineUnavailable as e:
        return {"ok": False, "volume": None, "muted": None,
                "reason": e.detail}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "volume": None, "muted": None,
                "reason": f"Could not read the master volume: {e}"}
    level = _pct_checked(current.get("volume")) \
        if isinstance(current, dict) else None
    muted = _muted_checked(current.get("muted")) \
        if isinstance(current, dict) else None
    if level is None or muted is None:
        return {"ok": False, "volume": level, "muted": muted,
                "reason": "The speaker volume or mute state could "
                          "not be read."}
    return {"ok": True, "volume": level,
            "muted": muted, "reason": ""}


def set_master_volume(level, backend=None) -> dict:
    """Set the master volume to an exact percent (0-100).

    Refused outside 0-100, never clamped. The set is READ BACK
    and compared — a mismatch is an honest failure. This touches
    the endpoint only; no app session is read or changed.
    """
    wanted, err = _validate_level(level)
    if err:
        return {"ok": False, "volume": None, "muted": None,
                "reason": err}
    try:
        be = _backend_or_real(backend)
        be.set_master_volume(wanted / 100.0)
        current = be.master()
    except _EngineUnavailable as e:
        return {"ok": False, "volume": None, "muted": None,
                "reason": e.detail}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "volume": None, "muted": None,
                "reason": f"Could not set the master volume: {e}"}
    now_level = _pct_checked(current.get("volume")) \
        if isinstance(current, dict) else None
    now_muted = _muted_checked(current.get("muted")) \
        if isinstance(current, dict) else None
    if now_level is None or now_muted is None:
        return {"ok": False, "volume": now_level, "muted": now_muted,
                "reason": "The speaker volume or mute state could "
                          "not be read back, so the change is not "
                          "confirmed."}
    if abs(now_level - wanted) > _READBACK_TOLERANCE_PCT:
        return {"ok": False, "volume": now_level, "muted": now_muted,
                "reason": f"Asked for {wanted}% master volume but the "
                          f"speakers read back {now_level}% — the "
                          "change did not land."}
    return {"ok": True, "volume": now_level, "muted": now_muted,
            "reason": ""}


def master_mute(mute, backend=None) -> dict:
    """Mute / unmute the master (speakers). Endpoint only — no
    app session is read or changed."""
    if not isinstance(mute, bool):
        return {"ok": False, "volume": None, "muted": None,
                "reason": f"Mute must be true or false (got {mute!r})."}
    try:
        be = _backend_or_real(backend)
        be.set_master_mute(mute)
        current = be.master()
    except _EngineUnavailable as e:
        return {"ok": False, "volume": None, "muted": None,
                "reason": e.detail}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "volume": None, "muted": None,
                "reason": f"Could not change the master mute: {e}"}
    now_level = _pct_checked(current.get("volume")) \
        if isinstance(current, dict) else None
    now_muted = _muted_checked(current.get("muted")) \
        if isinstance(current, dict) else None
    if now_level is None or now_muted is None:
        return {"ok": False, "volume": now_level, "muted": now_muted,
                "reason": "The speaker volume or mute state could "
                          "not be read back, so the change is not "
                          "confirmed."}
    if now_muted != mute:
        return {"ok": False, "volume": now_level, "muted": now_muted,
                "reason": f"Asked for master "
                          f"{'muted' if mute else 'unmuted'} but the "
                          f"speakers read back "
                          f"{'muted' if now_muted else 'unmuted'} — "
                          "the change did not land."}
    return {"ok": True, "volume": now_level, "muted": now_muted,
            "reason": ""}
