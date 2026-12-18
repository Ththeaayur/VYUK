"""Degradation notice (UI Phase 1, item 23).

The plain banner across the top of the centre stage when a voice
turn degrades because the voices / brain files are missing —
naming what's missing and the fix route. Dismissible, never
silent, never cryptic. It is the only banner on Home.

The two readiness checks are module-level callables (reassignable
— the repro pins them) that delegate to the offline pack's own
readiness functions (``core/voice/local_assets_*``): the ears are
the Whisper model, the voice is the Kokoro voice. A check that
cannot run reads as NOT ready (fail-closed: an unprovable voice
is a degraded voice, never a healthy one).

Installer Phase 3 (degradation wording): the banner's old text
claimed "She can still hear you through the cloud"
unconditionally — a lie for a user who never signed in, and a
lie with no connection. The claim is now conditioned on the two
facts it depends on:

- ``cloud_signed_in()`` — the Google OAuth sign-in, a local
  token-file check that never connects.
- ``cloud_reachable()`` — one short TCP probe of the cloud
  brain's host, cached for 60 s so a banner refresh never
  hammers the network (and never blocks the UI thread for more
  than the 1 s probe bound). Both are module-level callables,
  reassignable like the readiness checks, so tests pin the
  four signed-in x online cells without a network.

The same two facts ground the lite session's abilities line
(``core/voice/lite_client_session._getting_ready_line``): weather
needs the network, day/mail need the network AND the sign-in,
so the line only claims what this machine can actually do right
now.

``voice_downloading_note()`` is the per-reply "voice is still
downloading" note for the full session (F2, the lite
``_getting_ready_line()`` pattern): it names the voice stage's
real byte counts, and returns "" whenever the voice is NOT
downloading — a ready voice, or a voice that failed at runtime
rather than in download, gets no downloading claim.

``wake_word_note()`` is the "wake word arriving" message (F3):
the wake word needs the Vosk model, which lands with the voice
stage of the pack; until it does, the mic button is the way to
talk, and the app says so. It returns "" when the wake model is
ready, and never promises an arrival when the pack is idle or
has failed.
"""

from __future__ import annotations

import socket
import time

# The cloud brain's host, for the reachability probe: the claim
# being conditioned is "hear you through the cloud", so the probe
# targets the host the cloud brain itself connects to — not a
# generic internet host that could answer while Google does not.
# Module constants (tests point them at a loopback listener).
_CLOUD_PROBE_HOST = "generativelanguage.googleapis.com"
_CLOUD_PROBE_PORT = 443
_CLOUD_PROBE_TIMEOUT_S = 1.0
_CLOUD_PROBE_CACHE_TTL_S = 60.0

# Last reachability probe, {"at": monotonic, "value": bool}.
# A failed probe is cached exactly like a good one: an offline
# machine must not pay a socket attempt on every banner refresh.
_CLOUD_PROBE_CACHE: dict = {"at": 0.0, "value": False}

# Markers for a reply that already carries a downloading note
# (the lite getting-ready line, the wizard line, this note
# itself) — the full-session wrapper must not stack a second one.
_DOWNLOADING_MARKERS = (
    "still downloading",
    "still setting up",
    "getting myself ready",
    "still landing",
    "didn't finish downloading",
    "didn't download",
)


def whisper_ready() -> bool:
    """True when the ears (Whisper model) are on disk and usable."""
    try:
        from .voice.local_assets_whisper import (
            whisper_ready as _whisper_ready,
        )

        return bool(_whisper_ready())
    except Exception:  # noqa: BLE001 — unprovable ears: degraded
        return False


def kokoro_voice_ready() -> bool:
    """True when the voice (Kokoro model + voices) is usable."""
    try:
        from .voice.local_assets_kokoro import voice_ready as _voice_ready

        return bool(_voice_ready())
    except Exception:  # noqa: BLE001 — unprovable voice: degraded
        return False


def wake_model_ready() -> bool:
    """True when the wake-word (Vosk) model is on disk and usable."""
    try:
        from .voice.local_assets_piperwake import (
            wake_model_ready as _wake_ready,
        )

        return bool(_wake_ready())
    except Exception:  # noqa: BLE001 — unprovable wake: not ready
        return False


def pack_progress() -> dict:
    """One truthful snapshot of the offline pack's setup state
    (``core/voice/local_assets.pack_progress``), or {} when it
    cannot be read — an unreadable pack reads as "nothing known",
    never as a download in flight."""
    try:
        from .voice.local_assets import pack_progress as _pack_progress

        result = _pack_progress()
        return result if isinstance(result, dict) else {}
    except Exception:  # noqa: BLE001 — unreadable pack: no claims
        return {}


def cloud_signed_in() -> bool:
    """True when the user is signed in with Google (OAuth).

    A local token-file check (``gemini_oauth.is_signed_in``) —
    it never connects, so it is safe to call on every banner
    refresh. An unreadable sign-in reads as NOT signed in
    (fail-closed: never claim cloud hearing on an unprovable
    sign-in)."""
    try:
        from . import gemini_oauth as _oauth

        return bool(_oauth.is_signed_in())
    except Exception:  # noqa: BLE001 — unprovable sign-in: signed out
        return False


def _probe_cloud_reachable() -> bool:
    """One TCP connect to the cloud brain's host. True when it
    answers, False on any failure (no route, DNS failure,
    refused, timeout). Never raises. A single attempt, no retry:
    this is a fact read, not a connection."""
    try:
        with socket.create_connection(
                (_CLOUD_PROBE_HOST, _CLOUD_PROBE_PORT),
                timeout=_CLOUD_PROBE_TIMEOUT_S):
            from . import record_family as _rf

            _rf.record_egress_quiet(
                "network-host", "network-probe",
                purpose="background check that the cloud "
                        "brain is reachable, at most one "
                        "entry an hour",
                dedupe_seconds=3600)
            return True
    except Exception:  # noqa: BLE001 — any failure is "unreachable"
        return False


def cloud_reachable() -> bool:
    """True when the cloud brain's host answers, cached for 60 s.

    The cache is the whole point: the banner refreshes on a
    timer, and a socket attempt per refresh would be a probe
    loop. A stale cache re-probes once, on the caller's thread,
    bounded by the 1 s probe timeout."""
    now = time.monotonic()
    cached_at = _CLOUD_PROBE_CACHE.get("at", 0.0)
    if now - cached_at < _CLOUD_PROBE_CACHE_TTL_S:
        return bool(_CLOUD_PROBE_CACHE.get("value", False))
    value = _probe_cloud_reachable()
    _CLOUD_PROBE_CACHE["at"] = now
    _CLOUD_PROBE_CACHE["value"] = value
    return value


_INTERNET_PROBE_HOSTS = (
    ("one.one.one.one", 443),
    ("generativelanguage.googleapis.com", 443),
)
_INTERNET_PROBE_CACHE: dict = {"at": 0.0, "value": False}


def _probe_internet_reachable() -> bool:
    for host, port in _INTERNET_PROBE_HOSTS:
        try:
            with socket.create_connection(
                    (host, port), timeout=_CLOUD_PROBE_TIMEOUT_S):
                from . import record_family as _rf

                _rf.record_egress_quiet(
                    "network-host", "network-probe",
                    purpose="background check that the internet "
                            "is reachable, at most one entry "
                            "an hour",
                    dedupe_seconds=3600)
                return True
        except Exception:  # noqa: BLE001
            continue
    return False


def internet_reachable() -> bool:
    """True when the internet answers at all, cached for 60 s.

    Distinct from cloud_reachable: that probe answers for the
    cloud brain's host only, so a network where Google is
    blocked but the web works would read as offline for tasks
    that merely need the internet. This probe tries a generic
    host first, then the cloud host."""
    now = time.monotonic()
    cached_at = _INTERNET_PROBE_CACHE.get("at", 0.0)
    if now - cached_at < _CLOUD_PROBE_CACHE_TTL_S:
        return bool(_INTERNET_PROBE_CACHE.get("value", False))
    value = _probe_internet_reachable()
    _INTERNET_PROBE_CACHE["at"] = now
    _INTERNET_PROBE_CACHE["value"] = value
    return value


def cloud_hearing_available() -> bool:
    """True when the "hear you through the cloud" claim holds:
    signed in AND reachable. Either half missing makes the claim
    false — that is the whole conditioning."""
    return bool(cloud_signed_in()) and bool(cloud_reachable())


def _voice_stage(progress: dict) -> dict:
    """The pack's voice stage record, or {} when unknown."""
    try:
        stages = progress.get("stages") or []
        for stage in stages:
            if isinstance(stage, dict) and stage.get("stage") == "voice":
                return stage
    except Exception:  # noqa: BLE001 — unknown stage: no claims
        pass
    return {}


def _format_stage_bytes(info: dict) -> str:
    """"X of Y so far" for a downloading stage, or "" when the
    numbers are not knowable (never a fake percentage)."""
    try:
        from .voice.local_assets import format_bytes as _format_bytes

        done = int(info.get("done_bytes") or 0)
        total = info.get("total_bytes")
        if total:
            return (f"{_format_bytes(done)} of "
                    f"{_format_bytes(int(total))} so far")
        if done:
            return f"{_format_bytes(done)} in so far"
    except Exception:  # noqa: BLE001 — numbers are a nicety
        pass
    return ""


def text_has_downloading_note(text: str) -> bool:
    """True when ``text`` already carries a downloading note
    (the lite getting-ready line, the wizard line, this module's
    own note) — the full-session wrapper must not stack a second
    one on the same reply. Pure string match, never raises."""
    try:
        low = (text or "").lower()
        return any(marker in low for marker in _DOWNLOADING_MARKERS)
    except Exception:  # noqa: BLE001 — an unreadable text has no note
        return False


def voice_downloading_note() -> str:
    """The per-reply "voice is still downloading" note (F2), or
    "" when no such note is honest.

    Grounded in the pack's voice stage (the Kokoro voice is what
    speaks replies — the ears stage never makes a reply text-only,
    so it is never named here):

    - downloading / partial: the note, with real byte counts
      when they are known.
    - waiting behind a running pack: the plain note (the voice
      is queued behind the ears, and the pack is genuinely in
      flight).
    - paused: the paused note, with the resume pointer.
    - failed (stage error, or a failed run): the didn't-finish
      note — "still downloading" would be a lie about a dead run.
    - voice ready, or waiting with no run in flight: "" — the
      voice is not downloading, so nothing is claimed. (A voice
      that is ready on disk but fails at runtime is a load
      failure, not a download, and gets no downloading note.)
    """
    progress = pack_progress()
    voice = _voice_stage(progress)
    if voice.get("ready"):
        return ""
    state = voice.get("state")
    run_state = progress.get("state")
    if state in ("downloading", "partial"):
        numbers = _format_stage_bytes(voice)
        if numbers:
            return ("Voice is still downloading — the voice is "
                    f"{numbers}. VYUK answers in text until it lands.")
        return ("Voice is still downloading — VYUK answers in text "
                "until it lands.")
    if state == "waiting" and run_state == "downloading":
        return ("Voice is still downloading — VYUK answers in text "
                "until it lands.")
    if state == "paused" or run_state == "paused":
        return ("Voice download is paused — VYUK answers in text "
                "for now. Resume it from the strip at the top of "
                "the window or in Settings.")
    if voice.get("error") or run_state in ("failed", "error"):
        return ("The voice download didn't finish — VYUK answers in "
                "text for now. Retry from Settings → Voice.")
    return ""


def wake_word_note() -> str:
    """The "wake word arriving" message (F3), or "" when there is
    nothing honest to say about the wake word.

    The wake word ("Hey VYUK") needs the Vosk model, which lands
    with the pack's voice stage. While the pack is running and
    the model is not on disk yet, the message says the wake word
    is arriving AND that the mic button works now — push-to-talk
    is the fallback, and the user must not sit waiting for a
    wake word that cannot hear them yet. A paused run says
    paused; a failed run says it didn't finish (never "arriving"
    about a dead run); a wake model already on disk, or a pack
    that never started, gets no message at all."""
    if wake_model_ready():
        return ""
    progress = pack_progress()
    voice = _voice_stage(progress)
    state = voice.get("state")
    run_state = progress.get("state")
    if state in ("downloading", "partial") or (
            state == "waiting" and run_state == "downloading"):
        return ("The wake word ('Hey VYUK') is still downloading "
                "— press the mic button to talk for now.")
    if state == "paused" or run_state == "paused":
        return ("The wake word ('Hey VYUK') is paused with the "
                "download — press the mic button to talk for now. "
                "Resume it from the strip at the top of the window "
                "or in Settings.")
    if voice.get("error") or run_state in ("failed", "error"):
        return ("The wake word ('Hey VYUK') didn't download — press "
                "the mic button to talk for now. Retry from "
                "Settings → Voice.")
    return ""


def degradation_notice(*, signed_in: bool | None = None,
                       online: bool | None = None) -> dict | None:
    """The banner's content, or None when nothing is degraded.

    Returns {"text", "fix_route"} — the text names what's missing
    in plain words; fix_route is the real place to fix it
    (Settings -> Voice, where the pack is managed).

    The cloud-hearing sentence is conditioned on the two facts
    it depends on (Phase 3): ``signed_in`` (the Google OAuth
    sign-in) and ``online`` (the cloud brain's host answering).
    Either may be injected (tests pin the four cells); None
    reads the live fact. A signed-in, online user reads the old
    sentence verbatim; every other cell reads what is actually
    true instead — no cloud claim without a sign-in, no cloud
    claim without a connection, and typed input named as the
    way to talk meanwhile. The wake-word note rides along when
    the wake word is genuinely arriving (see ``wake_word_note``).
    """
    try:
        ears = bool(whisper_ready())
    except Exception:  # noqa: BLE001 — a failing check is degraded
        ears = False
    try:
        voice = bool(kokoro_voice_ready())
    except Exception:  # noqa: BLE001 — a failing check is degraded
        voice = False
    if ears and voice:
        return None
    missing = []
    if not ears:
        missing.append("her ears (speech recognition) are not ready")
    if not voice:
        missing.append("her voice is not ready")
    if signed_in is None:
        signed_in = cloud_signed_in()
    if online is None:
        # No probe when the sign-in already rules the cloud out:
        # the claim is false either way, and an offline machine
        # must not pay for a socket attempt it does not need.
        # But "not probed" is not "offline" — the wording below
        # must not claim "no connection" on an unprobed fact, so
        # unknown stays None (only the sign-in is named).
        online = cloud_reachable() if signed_in else None
    if signed_in and online:
        cloud_line = ("She can still hear you through the cloud, "
                      "but local voice will not work until the pack "
                      "finishes.")
    elif signed_in:
        cloud_line = ("The cloud brain can't be reached right now, "
                      "so she can't hear you through the cloud "
                      "either — type your message instead. Local "
                      "voice will work once the pack finishes.")
    elif online is False:
        cloud_line = ("She can't hear you through the cloud right "
                      "now — you're not signed in, and there's no "
                      "connection. Type your message instead. Local "
                      "voice will work once the pack finishes.")
    else:
        cloud_line = ("She can't hear you through the cloud until "
                      "you sign in with Google (Settings → Brain) "
                      "— type your message instead. Local voice "
                      "will work once the pack finishes.")
    text = ("Voice is degraded — " + " and ".join(missing) + ". "
            + cloud_line)
    try:
        wake = wake_word_note()
    except Exception:  # noqa: BLE001 — the wake note never breaks the banner
        wake = ""
    if wake:
        text += " " + wake
    return {"text": text, "fix_route": "Settings → Voice"}
