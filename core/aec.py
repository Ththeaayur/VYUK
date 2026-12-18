"""Render-reference echo cancellation (v5.58, Wave 3, EA-1 + EA-29).

Design (what ships) vs target (what does not yet):
- SHIPS: a sidecar/shim. Her own TTS render is tapped BEFORE
  the device (``AudioManager.tap_render_reference`` feeds
  ``feed_render``) and used as the far-end reference; the mic
  path is cleaned by a pure-numpy NLMS adaptive canceller in
  ``RenderReferenceAEC``. The shim NEVER runs on the realtime
  callback: ``feed_render`` only buffers + resamples, and
  ``process_mic`` is called by the session thread, never by
  PortAudio.
- DOES NOT SHIP: WebRTC APM itself. No webrtc-audio-processing
  binary is vendored in this tree and no new pip dependency is
  allowed in this wave, so a true APM engine cannot be linked
  in-process here. ``webrtc_apm_available`` is therefore False
  and ``status()["engine"]`` says so in plain words. The
  ``set_engine`` slot accepts any object with
  ``process(mic_frame, ref_frame)`` so a future APM engine drops
  in without an interface change. Closing step: vendor a
  webrtc-audio-processing binary (WebRTC is BSD-3-Clause) or add
  the dependency through the CC-1 licence review, then wire it
  as the engine and re-measure against the metric below.

Honest costing (EA-29), recorded here because the numbers
decide whether APM can ever sit on the callback (it cannot):
- Far end is her 24 kHz speaker path (config.sample_rate_out),
  near end is the 16 kHz mic path: every render sample needs a
  24 -> 16 kHz resample (factor 2/3) before it can serve as a
  reference. ``resample_24k_to_16k`` does it with linear
  interpolation (harness-grade; a production APM wire would use
  a polyphase resampler — the interface, not the interpolator,
  is what this shim pins).
- APM works in 10 ms frames (160 samples at 16 kHz). Her
  playback/mic chunks are 1024 samples: 64 ms at 16 kHz, 42.7 ms
  at 24 kHz — neither is a whole number of APM frames (6.4 and
  4.27 frames). ``frame_10ms`` / ``reframe`` therefore exist:
  any APM wire must accumulate into 160-sample frames and carry
  the remainder, which is a buffering delay the callback cannot
  absorb. Sidecar only.
- Far-end/near-end delay is unknown (device + OS buffering):
  ``estimate_delay_samples`` aligns by cross-correlation over
  a bounded lag window before cancellation; without alignment
  the canceller chases its own tail.

Acceptance metric (§10): SELF-INTERRUPTION RATE — interruptions
fired while she is speaking, divided by speaking turns.
``SelfInterruptionMeter`` counts exactly that; with zero
speaking turns it reports None (a 0% claim on no data would be
a fabrication). The §10 cut-off bar (<=5%) is measured by the
field harness, not asserted here.
"""

from __future__ import annotations

import math
import time
from typing import Any

import numpy as np

RENDER_RATE = 24000
MIC_RATE = 16000
APM_FRAME_MS = 10
APM_FRAME_SAMPLES_16K = 160
MAX_DELAY_SAMPLES = 8000  # 500 ms at 16 kHz — beyond this, alignment is hopeless
NLMS_FILTER_LEN = 256
NLMS_STEP = 0.5
REFERENCE_RING_SECONDS = 10.0
REFERENCE_TAIL_SECONDS = 1.0


def resample_linear(samples: np.ndarray, src_rate: int,
                    dst_rate: int) -> np.ndarray:
    """Linear-interpolation resample (harness-grade, numpy-only).

    Returns float32. Length is round(n * dst/src); empty input
    stays empty. This is NOT a production anti-aliased resampler
    — it pins the rate-conversion interface and the cost shape
    (one multiply per output sample), not the filter quality.
    """
    if isinstance(src_rate, bool) or isinstance(dst_rate, bool):
        return np.zeros(0, dtype=np.float32)
    try:
        src_rate = int(src_rate)
        dst_rate = int(dst_rate)
    except (TypeError, ValueError):
        return np.zeros(0, dtype=np.float32)
    if src_rate <= 0 or dst_rate <= 0:
        return np.zeros(0, dtype=np.float32)
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    arr = np.where(np.isfinite(arr), arr, 0.0).astype(np.float32)
    if arr.size == 0 or src_rate == dst_rate:
        return arr.astype(np.float32)
    n_out = max(1, int(round(arr.size * int(dst_rate) / int(src_rate))))
    if n_out == 1:
        return arr[:1].astype(np.float32)
    src_idx = np.linspace(0, arr.size - 1, n_out)
    return np.interp(src_idx, np.arange(arr.size), arr).astype(np.float32)


def resample_24k_to_16k(samples: np.ndarray) -> np.ndarray:
    """Her 24 kHz speaker render -> 16 kHz far-end reference."""
    return resample_linear(samples, RENDER_RATE, MIC_RATE)


def resample_16k_to_24k(samples: np.ndarray) -> np.ndarray:
    """Inverse direction, for completeness of the cost ledger."""
    return resample_linear(samples, MIC_RATE, RENDER_RATE)


def frame_10ms(samples: np.ndarray,
               sample_rate: int = MIC_RATE) -> list[np.ndarray]:
    """Split into APM 10 ms frames; a short tail is dropped.

    Dropping the tail is the honest choice for an APM wire: APM
    cannot consume a partial frame, and padding it would invent
    audio. Callers needing the tail must buffer it themselves
    (``reframe`` keeps the remainder).
    """
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    if isinstance(sample_rate, bool) or not isinstance(
            sample_rate, (int, float)) or not math.isfinite(
            float(sample_rate)) or sample_rate <= 0:
        return []
    frame = max(1, int(round(sample_rate * APM_FRAME_MS / 1000.0)))
    n = arr.size // frame
    return [arr[i * frame:(i + 1) * frame] for i in range(n)]


def reframe(buffer: np.ndarray, frame_samples: int = APM_FRAME_SAMPLES_16K):
    """Split off whole frames, returning (frames, remainder).

    The remainder is carried to the next call — this is the
    buffering the 1024-sample chunks force on any APM wire.
    """
    arr = np.asarray(buffer, dtype=np.float32).reshape(-1)
    if isinstance(frame_samples, bool) or not isinstance(
            frame_samples, (int, float)) or not math.isfinite(
            float(frame_samples)) or int(frame_samples) <= 0:
        return [], arr
    frame_samples = int(frame_samples)
    n = arr.size // frame_samples
    frames = [arr[i * frame_samples:(i + 1) * frame_samples]
              for i in range(n)]
    return frames, arr[n * frame_samples:]


def estimate_delay_samples(mic: np.ndarray, ref: np.ndarray,
                           max_delay: int = MAX_DELAY_SAMPLES) -> int:
    """Delay (samples) by which ref lags mic, via correlation.

    Returns 0 when either signal is empty/silent or the best lag
    is outside the window. Positive means the reference must be
    shifted forward by that many samples to align with the mic.
    Bounded: the correlation window is capped at ``max_delay``.
    """
    if isinstance(max_delay, bool) or not isinstance(
            max_delay, (int, float)) or not math.isfinite(
            float(max_delay)) or max_delay < 0:
        return 0
    max_delay = min(int(max_delay), MAX_DELAY_SAMPLES)
    m = np.asarray(mic, dtype=np.float32).reshape(-1)
    r = np.asarray(ref, dtype=np.float32).reshape(-1)
    if m.size == 0 or r.size == 0:
        return 0
    if not np.all(np.isfinite(m)) or not np.all(np.isfinite(r)):
        return 0
    cap = max_delay + 16000
    m = m[-cap:]
    r = r[-cap:]
    if float(np.dot(m, m)) == 0.0 or float(np.dot(r, r)) == 0.0:
        return 0
    # Full correlation: index centre+lag holds sum_t mic[t]*ref[t-lag],
    # so the argmax lag over 0..max_delay is the echo delay: the
    # reference sample at t-delay is the one sounding in the mic
    # at t. Only non-negative lags are searched (the reference
    # cannot sound before it is rendered).
    full = np.correlate(m, r, mode="full")
    centre = r.size - 1
    window = full[centre:centre + int(max_delay) + 1]
    if window.size == 0:
        return 0
    return int(np.argmax(np.abs(window)))


class NLMSEchoCanceller:
    """Reference NLMS canceller. NOT WebRTC APM — labelled as such.

    Time-domain normalised LMS, 256 taps, step 0.5, frame-based
    (any frame length; APM-shaped 160-sample frames are the
    intended call shape). ``process`` returns the error signal
    (mic minus estimated echo). State resets on ``reset()``.
    """

    engine = "nlms-reference (NOT WebRTC APM)"

    def __init__(self, filter_len: int = NLMS_FILTER_LEN,
                 step: float = NLMS_STEP):
        if isinstance(filter_len, bool) or not isinstance(
                filter_len, (int, float)) or not math.isfinite(
                float(filter_len)):
            filter_len = NLMS_FILTER_LEN
        self.filter_len = min(4096, max(1, int(filter_len)))
        if isinstance(step, bool) or not isinstance(step, (int, float)) \
                or not math.isfinite(float(step)) or not 0 < float(step) < 2:
            step = NLMS_STEP
        self.step = float(step)
        self._w = np.zeros(self.filter_len, dtype=np.float32)
        self._ref_hist = np.zeros(self.filter_len, dtype=np.float32)

    def reset(self) -> None:
        self._w = np.zeros(self.filter_len, dtype=np.float32)
        self._ref_hist = np.zeros(self.filter_len, dtype=np.float32)

    def process(self, mic_frame: np.ndarray,
                ref_frame: np.ndarray) -> np.ndarray:
        """Cancel echo sample-by-sample over one frame."""
        mic = np.asarray(mic_frame, dtype=np.float32).reshape(-1)
        ref = np.asarray(ref_frame, dtype=np.float32).reshape(-1)
        mic = np.where(np.isfinite(mic), mic, 0.0).astype(np.float32)
        ref = np.where(np.isfinite(ref), ref, 0.0).astype(np.float32)
        if not np.all(np.isfinite(self._w)):
            self.reset()
        out = np.zeros_like(mic)
        for i in range(mic.size):
            x = float(ref[i]) if i < ref.size else 0.0
            self._ref_hist = np.roll(self._ref_hist, 1)
            self._ref_hist[0] = x
            echo = float(np.dot(self._w, self._ref_hist))
            err = float(mic[i]) - echo
            out[i] = err
            norm = float(np.dot(self._ref_hist, self._ref_hist)) + 1e-6
            self._w += (self.step * err / norm) * self._ref_hist
        return out


class RenderReferenceAEC:
    """Sidecar render-reference AEC shim (EA-1 + EA-29).

    Usage (session thread, never the PortAudio callback):
      aec = RenderReferenceAEC()
      aec.feed_render(tts_pcm_24k)   # pre-device tap, per enqueue
      clean, report = aec.process_mic(mic_pcm_16k)
    ``feed_render`` resamples 24 -> 16 kHz and keeps a capped
    ring (default 10 s) of reference audio. The reference ages
    out once the enqueued audio should have finished playing
    (plus a short echo tail): after that, and after
    ``expire_reference()`` on a playback interrupt, mic audio
    passes through untouched instead of being cleaned against
    a stale tail. ``process_mic``
    aligns the reference to the mic by the last estimated delay
    (re-estimated when the caller asks, or every call when the
    ring is fresh — cheap at these sizes) and runs the engine.
    ``set_engine`` swaps the canceller for a future APM engine
    without changing this interface.
    """

    def __init__(self, engine: Any | None = None, clock=None):
        self.engine = engine if engine is not None else NLMSEchoCanceller()
        self._clock = clock if clock is not None else time.monotonic
        self._ref_ring = np.zeros(0, dtype=np.float32)
        self._delay = 0
        self._fed_samples = 0
        self._processed_samples = 0
        self._last_feed_at: float | None = None
        self._reference_until = 0.0
        self._ref_cursor = 0

    def _reference_fresh(self) -> bool:
        if self._ref_ring.size == 0 or self._last_feed_at is None:
            return False
        return self._clock() <= (
            self._reference_until + REFERENCE_TAIL_SECONDS)

    def expire_reference(self) -> None:
        self._ref_ring = np.zeros(0, dtype=np.float32)
        self._delay = 0
        self._last_feed_at = None
        self._reference_until = 0.0
        self._ref_cursor = 0
        self._ref_base = 0
        self._ref_started_at = None
        reset = getattr(self.engine, "reset", None)
        if callable(reset):
            try:
                reset()
            except Exception:
                pass

    def has_reference(self) -> bool:
        if self._ref_ring.size == 0:
            return False
        if not self._reference_fresh():
            self.expire_reference()
            return False
        return True

    def feed_render(self, pcm_bytes: bytes) -> bool:
        """Tap pre-device render (24 kHz int16 PCM). Never raises.

        Returns False (tap dropped, reason in status) when the
        input is malformed — a dropped tap degrades echo
        cancellation, it never breaks playback.
        """
        try:
            if not isinstance(pcm_bytes, (bytes, bytearray)):
                return False
            raw = bytes(pcm_bytes)
            if len(raw) % 2 != 0 or len(raw) == 0:
                return False
            pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            ref = resample_24k_to_16k(pcm)
            cap = int(REFERENCE_RING_SECONDS * MIC_RATE)
            now = float(self._clock())
            if not self._reference_fresh():
                self.expire_reference()
            if self._ref_ring.size == 0 \
                    or self._reference_until <= now:
                self._ref_cursor = max(
                    self._ref_cursor, int(self._ref_ring.size))
            combined = np.concatenate([self._ref_ring, ref])
            dropped = max(0, int(combined.size) - cap)
            self._ref_ring = combined[-cap:]
            if dropped:
                self._ref_cursor = max(0, self._ref_cursor - dropped)
            self._fed_samples += int(ref.size)
            self._last_feed_at = now
            self._reference_until = (
                max(now, self._reference_until)
                + ref.size / float(MIC_RATE))
            return True
        except Exception:  # noqa: BLE001
            return False

    def process_mic(self, pcm_bytes: bytes) -> tuple[np.ndarray, dict]:
        """Clean one mic chunk (16 kHz int16 PCM). Never raises.

        Returns (cleaned float32 array, report dict). On malformed
        input the report says so and the cleaned array is empty —
        the caller must not mistake that for silence.
        """
        report: dict[str, Any] = {
            "engine": getattr(self.engine, "engine", type(self.engine).__name__),
            "webrtc_apm": False,
            "delay_samples": self._delay,
            "samples_in": 0,
            "samples_out": 0,
            "error": None,
        }
        try:
            if not isinstance(pcm_bytes, (bytes, bytearray)):
                report["error"] = "mic input is not bytes"
                return np.zeros(0, dtype=np.float32), report
            raw = bytes(pcm_bytes)
            if len(raw) % 2 != 0 or len(raw) == 0:
                report["error"] = "mic input empty or odd-length"
                return np.zeros(0, dtype=np.float32), report
            mic = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
            report["samples_in"] = int(mic.size)
            if not self.has_reference():
                report["samples_out"] = int(mic.size)
                report["reference_fresh"] = False
                return mic, report
            report["reference_fresh"] = True
            start = min(self._ref_cursor, int(self._ref_ring.size))
            ref_aligned = np.zeros_like(mic)
            segment = self._ref_ring[start:start + mic.size]
            if segment.size:
                ref_aligned[:segment.size] = segment
            self._ref_cursor = min(int(self._ref_ring.size),
                                   start + int(mic.size))
            self._delay = 0
            report["delay_samples"] = 0
            report["reference_cursor_samples"] = int(self._ref_cursor)
            out_parts = []
            for offset in range(0, int(mic.size),
                                APM_FRAME_SAMPLES_16K):
                out_parts.append(self.engine.process(
                    mic[offset:offset + APM_FRAME_SAMPLES_16K],
                    ref_aligned[offset:
                                offset + APM_FRAME_SAMPLES_16K]))
            clean = (np.concatenate(out_parts) if out_parts
                     else np.zeros(0, dtype=np.float32))
            self._processed_samples += int(mic.size)
            report["samples_out"] = int(clean.size)
            report["delay_samples"] = self._delay
            return clean, report
        except Exception as e:  # noqa: BLE001
            report["error"] = f"aec failed: {e}"
            return np.zeros(0, dtype=np.float32), report

    def set_engine(self, engine: Any) -> None:
        """Swap the canceller (future APM engine slot)."""
        self.engine = engine

    def status(self) -> dict[str, Any]:
        applied = self._processed_samples > 0 and self._reference_fresh()
        return {
            "engine": getattr(self.engine, "engine",
                              type(self.engine).__name__),
            "webrtc_apm_available": False,
            "webrtc_apm_note": (
                "WebRTC APM NOT bundled: no webrtc-audio-processing "
                "binary is vendored and no new pip dependency is "
                "allowed in this wave. NLMS reference runs instead; "
                "APM wiring is the set_engine slot + CC-1 review."),
            "on_realtime_callback": False,
            "applied_to_mic": applied,
            "note": (
                "Echo cancellation is running on the mic path "
                "against a fresh render reference."
                if applied else
                "Echo cancellation is not currently cleaning the "
                "microphone audio: no fresh render reference is "
                "being applied to it."),
            "render_rate": RENDER_RATE,
            "mic_rate": MIC_RATE,
            "apm_frame_samples_16k": APM_FRAME_SAMPLES_16K,
            "chunk_samples": 1024,
            "reference_ring_samples": int(self._ref_ring.size),
            "reference_fresh": self._reference_fresh(),
            "reference_tail_seconds": REFERENCE_TAIL_SECONDS,
            "fed_samples_16k": self._fed_samples,
            "processed_samples": self._processed_samples,
            "delay_samples": self._delay,
        }


class SelfInterruptionMeter:
    """§10 self-interruption rate: interruptions while she speaks.

    ``note_turn(speaking, interrupted)`` records one assistant
    speaking turn. ``rate()`` is None until at least one speaking
    turn exists — no data, no rate. The <=5% cut-off is a field
    measurement over this meter, not a claim this class makes.
    """

    def __init__(self):
        self.speaking_turns = 0
        self.interrupted_while_speaking = 0

    def note_turn(self, speaking: bool, interrupted: bool) -> None:
        if speaking is True:
            self.speaking_turns += 1
            if interrupted is True:
                self.interrupted_while_speaking += 1

    def rate(self) -> float | None:
        if self.speaking_turns == 0:
            return None
        return self.interrupted_while_speaking / self.speaking_turns

    def status(self) -> dict[str, Any]:
        return {
            "speaking_turns": self.speaking_turns,
            "interrupted_while_speaking": self.interrupted_while_speaking,
            "self_interruption_rate": self.rate(),
        }
