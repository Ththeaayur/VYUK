"""PF-16 voice lock — on-device-only speaker verification, gated.

Conditions (absolute, from the task):
  * Templates live on-device only, never egress. This module
    contains NO network code — no imports of requests, urllib,
    socket, http, or any cloud client — and stores templates
    only in the caller-supplied store (a local mapping). A
    template is a unit-normalised embedding vector; raw audio is
    never stored here.
  * No hosted verifier, ever. Verification is cosine similarity
    between a fresh embedding and the enrolled template, against
    a threshold, computed locally in this module.
  * The embedding ENGINE is injected (a callable). No engine is
    bundled, no engine is imported, and no engine is a new
    dependency: SpeechBrain / Resemblyzer would both be new
    heavy dependencies whose pre-trained WEIGHTS have no
    commercial-redistribution clearance (see
    core/wake_licences.py). Until the coordinator clears one
    specific weights file and its dependencies, `VoiceLock`
    has no engine and `verify()` returns "unavailable" — it
    does NOT fall back to a weaker substitute (a hand-rolled
    MFCC-distance check does not separate speaker from phrase
    and would false-accept the owner's own voice saying
    anything, and anyone else's voice saying the wake phrase).

v5.58 status: PF-16 does NOT ship. This module is the
on-device-only store + verification protocol, tested with an
injected stub embedder; the product behaviour with no engine
is "unavailable", which is honest and safe, and the existing
session-provenance lock (config.session_provenance_lock) is
untouched — it is a session lock, not voice verification, and
this module neither renames nor replaces it.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

DEFAULT_VERIFY_THRESHOLD = 0.75
MIN_VERIFY_THRESHOLD = 0.5
MIN_EMBEDDING_DIM = 16
MAX_EMBEDDING_DIM = 4096
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_S = 600.0


def _valid_speaker_id(speaker_id) -> bool:
    return (isinstance(speaker_id, str)
            and 0 < len(speaker_id.strip()) <= 64
            and speaker_id.strip() == speaker_id)


def _normalise(vector: list[float]) -> list[float] | None:
    try:
        values = [float(v) for v in vector]
    except (TypeError, ValueError):
        return None
    if not values or any(isinstance(v, bool) for v in vector):
        return None
    if not MIN_EMBEDDING_DIM <= len(values) <= MAX_EMBEDDING_DIM:
        return None
    if any(not math.isfinite(v) for v in values):
        return None
    norm = math.sqrt(sum(v * v for v in values))
    if norm <= 0 or not math.isfinite(norm):
        return None
    return [v / norm for v in values]


def _cosine(a: list[float], b: list[float]) -> float | None:
    if len(a) != len(b) or not a:
        return None
    return sum(x * y for x, y in zip(a, b))


@dataclass
class VoiceLock:
    """On-device speaker template store + verifier.

    `embedder` maps audio bytes (or a caller-side feature blob)
    to an embedding vector, or None when no engine is available.
    The lock never calls out: embedding computation happens in
    the injected engine, on-device, by the caller's choice of a
    cleared engine — never here, never over a network.
    """

    threshold: float = DEFAULT_VERIFY_THRESHOLD
    embedder: object = None
    clock: object = None
    _templates: dict[str, list[float]] = field(default_factory=dict)
    _failures: dict[str, int] = field(default_factory=dict)
    _locked_until: dict[str, float] = field(default_factory=dict)

    def _now(self) -> float:
        try:
            value = float(self.clock()) if callable(self.clock) \
                else time.monotonic()
        except Exception:
            return time.monotonic()
        return value if math.isfinite(value) else time.monotonic()

    @property
    def engine_available(self) -> bool:
        return self.embedder is not None

    def enrol(self, speaker_id: str, embedding: list[float]) -> bool:
        """Stores a UNIT-NORMALISED template, on-device only.
        Returns False (and stores nothing) for a degenerate
        embedding. Raw audio is never accepted here."""
        normalised = _normalise(embedding)
        if normalised is None or not _valid_speaker_id(speaker_id):
            return False
        self._templates[speaker_id] = normalised
        self._failures.pop(speaker_id, None)
        self._locked_until.pop(speaker_id, None)
        return True

    def enrolled(self, speaker_id: str) -> bool:
        return _valid_speaker_id(speaker_id) \
            and speaker_id in self._templates

    def forget(self, speaker_id: str) -> bool:
        if not _valid_speaker_id(speaker_id):
            return False
        self._failures.pop(speaker_id, None)
        self._locked_until.pop(speaker_id, None)
        return self._templates.pop(speaker_id, None) is not None

    def verify(self, speaker_id: str,
               embedding: list[float]) -> dict:
        """Verify a fresh embedding against the enrolled template.

        Returns a dict with `status`: 'verified' / 'rejected' /
        'locked' / 'not-enrolled' / 'unavailable'. Repeated
        rejections lock the speaker for LOCKOUT_S; a correct
        embedding is refused while locked, and locked attempts
        do not extend the lock. 'unavailable' is the
        v5.58 product state (no cleared engine, or no usable
        embedding) — and it is NOT a pass: callers must treat
        anything but 'verified' as "do not treat as the owner".
        """
        if not _valid_speaker_id(speaker_id) \
                or speaker_id not in self._templates:
            return {"status": "not-enrolled", "score": None}
        if isinstance(self.threshold, bool) \
                or not isinstance(self.threshold, (int, float)) \
                or not math.isfinite(self.threshold) \
                or not MIN_VERIFY_THRESHOLD <= self.threshold <= 1:
            return {"status": "unavailable", "score": None}
        now = self._now()
        locked_until = self._locked_until.get(speaker_id, 0.0)
        if now < locked_until:
            return {"status": "locked", "score": None,
                    "retry_after_s": locked_until - now}
        normalised = _normalise(embedding)
        if normalised is None:
            return {"status": "unavailable", "score": None}
        score = _cosine(self._templates[speaker_id], normalised)
        if score is None or not math.isfinite(score):
            return {"status": "unavailable", "score": None}
        if score >= self.threshold:
            self._failures.pop(speaker_id, None)
            self._locked_until.pop(speaker_id, None)
            return {"status": "verified", "score": score}
        failures = self._failures.get(speaker_id, 0) + 1
        self._failures[speaker_id] = failures
        if failures >= MAX_FAILED_ATTEMPTS:
            self._locked_until[speaker_id] = now + LOCKOUT_S
            self._failures[speaker_id] = 0
            return {"status": "locked", "score": None,
                    "retry_after_s": LOCKOUT_S}
        return {"status": "rejected", "score": score}


# Phase 18 §2 (D-PROV-3 / R-18-1): the owner-voice call site.
# No engine is cleared (see module docstring), so the product
# state is "unavailable" — and it is NOT a pass. tools_gate's
# voice_confirm_allowed() consults this FIRST: when R-18-1
# clears an engine, this is the one site that lights up (the
# caller passes the cleared lock + a fresh embedding; a
# "verified" result then allows a spoken yes on its own).
# Callers must treat anything but "verified" as "do not treat
# as the owner" — "unavailable" falls through to the
# session-provenance proof, never to a pass.
def owner_voice_status(lock: "VoiceLock | None" = None,
                       embedding: list[float] | None = None) -> dict:
    """The owner's voice-verification status. Bare (production
    today): {"status": "unavailable"} — no engine, no template,
    nothing to verify against. With a cleared lock + a fresh
    embedding: that lock's verify() result for "owner". Never
    raises; a broken verify reads as unavailable."""
    if lock is None or embedding is None:
        return {"status": "unavailable",
                "reason": "no voiceprint engine cleared (R-18-1)",
                "score": None}
    try:
        return lock.verify("owner", embedding)
    except Exception:  # noqa: BLE001 — a broken verify is unavailable
        return {"status": "unavailable",
                "reason": "voice verification failed",
                "score": None}
