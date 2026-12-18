"""Live meeting capture -> transcription -> notes (R7-4, meetily pattern).

The pattern, not the code: meetily (Zackriya-Solutions/meetily, MIT,
32.5k stars) is a Tauri/Rust + Next.js app — nothing in it can be
adopted by a Python/PySide6 tree. What is built here is VYUK's own
code for the same shape: capture a live meeting, transcribe it
on-device, and produce notes from the transcript, with nothing
leaving the machine.

Gap this closes (proven read-only before writing):
- core/daily_meeting.py:178 — produce_meeting_notes(transcript, gate)
  takes a TRANSCRIPT string; the meeting flow was transcript-in only.
- core/voice/asr.py:185 — transcribe_with_words / transcribe_text
  (faster-whisper, already declared, already the session engine) had
  NO callers except the availability probe; the tree had no
  ``transcribe*`` funnel tool (recorded at
  core/funnel/toolbox_tokens.py:441-449).
- No live meeting capture existed anywhere (no record_meeting /
  capture_meeting). GAPS-20 (D-10) wired the system-audio
  loopback into the session: core/loopback.py now opens a real
  capture session (pyaudiowpatch-subprocess rung, sounddevice
  rung as fallback) and start_meeting takes an explicit opt-in
  ``system_audio`` parameter (a device name, or "default"). The
  system track is a second 16 kHz mono int16 WAV, transcribed
  alongside the mic track. PyAudioWPatch is NOT a declared
  dependency (Windows-only wheel, known-optional); its licence
  (Apache-2.0) is recorded in THIRD_PARTY_LICENSES.md.

Consent + visibility (hard, the MediaPipe privacy pattern):
capture starts ONLY on the user's explicit per-session say-so — the
start_meeting tool call itself, gated by
capture_guard.ensure_capture_allowed("microphone") (durable grant or
a per-session ask; a Settings-off mic or a denylisted foreground
window refuses). The system-audio track is an ADDITIONAL explicit
opt-in: start_meeting's ``system_audio`` parameter names a device,
and the track is gated by ensure_capture_allowed("system_audio")
(the per-session ask + the denylist; there is no durable Settings
toggle for system audio yet — see capture_guard — so the ask is
its gate). The on-screen recording indicator is live for the
whole capture (note_capture_started / note_capture_ended bracket
the session, including transcription), and stopping is one action
(stop_meeting). No audio leaves the machine: the WAVs, the
transcript and the notes are written to the user's data dir only,
and this module imports no network module at all (asserted by the
suite).

NO diarisation in this batch: speaker labels need pyannote (torch +
gated Hugging Face models) — not available. The transcript is one
undifferentiated track, labelled "meeting audio", and the stop result
says so plainly — with a system-audio track the transcript has two
source-labelled sections ([microphone] / [system audio]) and still
no speaker labels inside either section. Do not promise speaker ID.

Shape:
- 16 kHz mono int16 WAV, streamed to disk per audio callback
  (bounded memory — a meeting is hours long, never held in RAM).
- Transcription in 120 s segments through asr.transcribe_with_words.
- Meeting cap 4 hours; the cap is a guardrail, surfaced honestly
  in status/stop, never a silent cut. The system-audio track
  shares the cap: its own WAV stops at 4 hours with the reason
  surfaced in the stop result.
- The system track (GAPS-20): a second 16 kHz mono int16 WAV,
  ``<stem>_system.wav``, fed by the loopback session's converted
  frames (float32 stereo at the device rate -> 16 kHz mono int16,
  core/loopback._to_meeting_pcm). Transcribed alongside the mic
  track; the notes are built from the two source-labelled sections.
- transcribe_audio resamples foreign-rate WAVs to 16 kHz EXPLICITLY
  (linear interpolation, own code, documented) because asr.py
  refuses non-16 kHz input rather than silently resampling — so the
  tree's own 44.1 kHz record_audio clips are transcribable too.
"""

from __future__ import annotations

import json
import struct
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

from . import capture_guard
from . import loopback
from . import meeting_live
from .daily_meeting import MeetingGate, produce_meeting_notes
from .skills_media_helpers import _DATA_DIR
from core.funnel.tools_registry_core import _funnel_only_fn


_SAMPLE_RATE = 16000  # config.py:548 sample_rate_in=16000; asr.py takes 16 kHz only
_SEGMENT_SECONDS = 120  # transcription segment, matching record_audio's 120 s cap shape
_MAX_MEETING_SECONDS = 4 * 3600  # guardrail cap; surfaced, never a silent cut
_MEETING_DIR = "recordings"  # same dir record_audio writes to (skills_media_helpers._DATA_DIR)

# Build Phase 4 (live layer): one live-transcription chunk is 60 s
# of 16 kHz mono int16 audio — the first live segment appears after
# about a minute of talking, and a meeting shorter than that has no
# live transcript (the stop-time full pass still covers it).
_LIVE_CHUNK_SECONDS = 60
_LIVE_CHUNK_BYTES = _LIVE_CHUNK_SECONDS * _SAMPLE_RATE * 2

# Phase 16 (16d): in translation mode the chunk is 15 s (plan
# section 4c D2, ruling R-16-6) — a 60 s chunk means a translated
# sentence lands up to a minute late, unusable as "live". 15 s is
# the design point: short enough to feel like translation, long
# enough that Whisper keeps sentence context and Gemini is not
# called twice a minute per track. The 60 s default for
# non-translation meetings is untouched.
_TRANSLATION_CHUNK_SECONDS = 15

# Honest absence, stated wherever a transcript is shown: no speaker
# labels until a diarisation path exists (pyannote needs torch +
# gated HF models — not available).
_NO_DIARISATION = (
    "Speaker labels are not available in this build — the transcript "
    "below is one undifferentiated track of the meeting audio "
    "(no diarisation path exists yet)."
)

# The two-track transcript: the sections are labelled by SOURCE
# (which side of the call the audio came from), not by speaker —
# there are still no speaker labels inside either section.
_NO_DIARISATION_TWO_TRACK = (
    "Speaker labels are not available in this build — the transcript "
    "below has two sections, [microphone] (this side of the call) "
    "and [system audio] (the other side), and neither section has "
    "speaker labels (no diarisation path exists yet)."
)


def _meeting_dir() -> Path:
    """data/recordings/ — the user's data dir, same as record_audio."""
    target = _DATA_DIR / _MEETING_DIR
    target.mkdir(parents=True, exist_ok=True)
    return target


def _meeting_stem() -> str:
    """meeting_YYYYMMDD_HHMMSS — the meeting's date in the name."""
    return "meeting_" + datetime.now().strftime("%Y%m%d_%H%M%S")


def _meeting_system_path(wav_path: Path) -> Path:
    """The system-audio WAV next to the mic WAV: <stem>_system.wav."""
    return wav_path.with_name(f"{wav_path.stem}_system.wav")


def _meeting_path() -> Path:
    """A fresh recording path — a second meeting in the same second
    never overwrites the first one's WAV (appends _2, _3, ...)."""
    directory = _meeting_dir()
    stem = _meeting_stem()
    path = directory / f"{stem}.wav"
    n = 2
    while path.exists():
        path = directory / f"{stem}_{n}.wav"
        n += 1
    return path


def _resample_to_16k(pcm_bytes: bytes, src_rate: int) -> bytes:
    """Linear-interpolation resample of mono int16 PCM to 16 kHz.

    Own code, explicit, documented — asr.py refuses non-16 kHz input
    rather than silently resampling, so a foreign-rate WAV (e.g. a
    44.1 kHz record_audio clip) is converted HERE, in the open, before
    it reaches the engine. src_rate == 16000 returns the input
    unchanged.
    """
    if isinstance(src_rate, bool) or not isinstance(src_rate, int):
        raise ValueError("src_rate must be a whole number of Hz")
    if src_rate <= 0:
        raise ValueError("src_rate must be positive")
    if len(pcm_bytes) % 2:
        raise ValueError("pcm_bytes must hold whole int16 samples")
    if src_rate == _SAMPLE_RATE:
        return bytes(pcm_bytes)
    n_in = len(pcm_bytes) // 2
    if n_in == 0:
        return b""
    samples = struct.unpack(f"<{n_in}h", pcm_bytes[: n_in * 2])
    n_out = max(1, round(n_in * _SAMPLE_RATE / src_rate))
    step = n_in / n_out
    out = []
    for i in range(n_out):
        pos = i * step
        j = int(pos)
        frac = pos - j
        a = samples[j]
        b = samples[j + 1] if j + 1 < n_in else a
        out.append(int(a + frac * (b - a)))
    return struct.pack(f"<{len(out)}h", *out)


def _transcribe_pcm(pcm_bytes: bytes,
                    language: str | None = None) -> dict[str, Any]:
    """One asr.py call (the seam the suite/prover patch).

    Lazy import so this module imports cleanly where faster-whisper
    is absent; asr.py itself never raises for a missing engine —
    it returns engine="unavailable" with an error string.
    Phase 16 (16d): ``language`` pins the source language for
    Whisper when a translation pair is set; None (the default)
    keeps auto-detect, exactly as before.
    """
    from .voice import asr

    return dict(asr.transcribe_with_words(pcm_bytes, language=language))


# Phase 16 (16d): test seams for the live translator and speaker,
# the same shape as _CAPTURE_BACKEND. A translate fn takes
# (text, source_display, target_display) and returns
# (translation|None, error|None, milliseconds); a speak fn takes
# (text, target_code, target_voice) and returns (ok, error|None).
_TRANSLATE_FN: Any = None
_SPEAK_FN: Any = None


def set_translate_fn(fn: Any) -> None:
    """Inject the live translator (tests only); None restores the real one."""
    global _TRANSLATE_FN  # noqa: PLW0603 — the seam is the point
    _TRANSLATE_FN = fn


def set_speak_fn(fn: Any) -> None:
    """Inject the live-translation speaker (tests only); None restores the real one."""
    global _SPEAK_FN  # noqa: PLW0603 — the seam is the point
    _SPEAK_FN = fn


def _translate_one_text(text: str, src: str, dst: str):
    """One live chunk through the existing translator
    (``audio_localise._translate_segments`` — the cloud Gemini
    brain, $0 through the free tier via VYUK OAuth). Returns
    (translation|None, error|None, milliseconds). Never raises."""
    import time as _time

    if _TRANSLATE_FN is not None:
        try:
            return _TRANSLATE_FN(text, src, dst)
        except Exception as exc:  # noqa: BLE001 — a broken seam
            return None, f"translation failed: {exc}", 0.0
    start = _time.monotonic()
    try:
        from . import audio_localise as _al

        translations, error = _al._translate_segments(
            [{"text": text}], src, dst)
    except Exception as exc:  # noqa: BLE001 — offline / no sign-in
        return None, f"translation failed: {exc}", \
            (_time.monotonic() - start) * 1000.0
    ms = (_time.monotonic() - start) * 1000.0
    if error is not None:
        return None, error, ms
    if not translations:
        return None, ("refused: the translation came back empty. "
                      "Nothing was stored."), ms
    return translations[0], None, ms


def _translate_many(texts, src: str, dst: str):
    """The stop-time re-translate: every pending segment at once
    through the existing translator. Returns
    (translations|None, error|None, milliseconds). Never raises."""
    import time as _time

    if _TRANSLATE_FN is not None:
        out = []
        start = _time.monotonic()
        for text in texts:
            translated, error, _ms = _translate_one_text(text, src, dst)
            if error is not None:
                return None, error, (_time.monotonic() - start) * 1000.0
            out.append(translated)
        return out, None, (_time.monotonic() - start) * 1000.0
    start = _time.monotonic()
    try:
        from . import audio_localise as _al

        translations, error = _al._translate_segments(
            [{"text": text} for text in texts], src, dst)
    except Exception as exc:  # noqa: BLE001 — offline / no sign-in
        return None, f"translation failed: {exc}", \
            (_time.monotonic() - start) * 1000.0
    ms = (_time.monotonic() - start) * 1000.0
    if error is not None:
        return None, error, ms
    return translations, None, ms


def _speak_translation(text: str, target_code: str, target_voice: str):
    """Speak one translated chunk in the target language's Kokoro
    voice (Phase 16, 16d D4). Returns (ok, error|None). Never raises."""
    if _SPEAK_FN is not None:
        try:
            return _SPEAK_FN(text, target_code, target_voice)
        except Exception as exc:  # noqa: BLE001 — a broken seam
            return False, f"spoken translation failed: {exc}"
    try:
        from .desktop import kokoro_voice as _kv

        result = _kv.speak(text, language=target_code,
                           voice=target_voice)
    except Exception as exc:  # noqa: BLE001 — TTS never breaks
        return False, f"Kokoro speak failed: {exc}"  # the meeting
    if isinstance(result, dict) and result.get("ok"):
        return True, None
    reason = ""
    if isinstance(result, dict):
        reason = str(result.get("error") or "")
    return False, reason or "Kokoro speak failed"


def _resolve_language(name):
    """A language from the 9-language table, by code ('ja'),
    display name ('Japanese'), or common alias ('mandarin',
    'chinese'). Returns the Language entry, or None."""
    if not name:
        return None
    from . import languages as _languages

    key = str(name).strip().lower()
    if not key:
        return None
    # Aliases first: they encode the deliberate defaults (english
    # -> en-gb, the product home) that the display-name loop cannot
    # express — both Englishes display as "English" and the loop
    # would hit en-us first.
    aliases = {"mandarin": "cmn", "chinese": "cmn", "zh": "cmn",
               "portuguese": "pt-br", "pt": "pt-br",
               "english": "en-gb", "en": "en-gb",
               "japanese": "ja", "ja": "ja", "jp": "ja",
               "hindi": "hi", "hi": "hi", "spanish": "es", "es": "es",
               "french": "fr-fr", "fr": "fr-fr",
               "italian": "it", "it": "it",
               "हिन्दी": "hi", "हिंदी": "hi", "日本語": "ja",
               "中文": "cmn", "普通话": "cmn", "español": "es",
               "français": "fr-fr", "italiano": "it",
               "português": "pt-br"}
    code = aliases.get(key)
    if code:
        return _languages.language_by_code(code)
    for entry in _languages.LANGUAGES:
        if key == entry.code.lower():
            return entry
        if key == entry.display.lower():
            return entry
        if key == entry.label.split(" \u2014 ")[0].strip().lower():
            return entry
    return None


def _language_names() -> str:
    """The translatable languages, for refusal messages — display
    names deduped (both Englishes display as "English")."""
    from . import languages as _languages

    seen: list[str] = []
    for entry in _languages.LANGUAGES:
        if entry.display not in seen:
            seen.append(entry.display)
    return ", ".join(seen)



def _format_range(start: float, end: float) -> str:
    def _stamp(seconds: float) -> str:
        total = int(round(seconds))
        return f"{total // 60}:{total % 60:02d}"
    return f"{_stamp(start)}-{_stamp(end)}"


def _partial_note(failed: list[dict[str, Any]], total_chunks: int) -> str:
    ranges = ", ".join(
        _format_range(f["start"], f["end"]) for f in failed[:5])
    more = f" and {len(failed) - 5} more" if len(failed) > 5 else ""
    return (f"Partial transcript: {len(failed)} of {total_chunks} "
            f"chunks could not be transcribed ({ranges}{more}); "
            "those parts of the recording are missing below.")


def _transcribe_wav_chunks(path: Path) -> dict[str, Any]:
    with wave.open(str(path), "rb") as wav:
        channels = wav.getnchannels()
        sampwidth = wav.getsampwidth()
        rate = wav.getframerate()
        n_frames = wav.getnframes()
        if channels != 1 or sampwidth != 2:
            return {
                "chunks": [], "failed": [], "total_chunks": 0,
                "engine": "unavailable",
                "error": (f"unsupported WAV format: {channels} channel(s), "
                          f"{sampwidth * 8}-bit — this path takes mono 16-bit only"),
            }
        if rate <= 0 or rate > 384000:
            return {
                "chunks": [], "failed": [], "total_chunks": 0,
                "engine": "unavailable",
                "error": (f"unsupported WAV sample rate: {rate} Hz — "
                          "the file header looks corrupt"),
            }
        if n_frames == 0:
            return {"chunks": [], "failed": [], "total_chunks": 0,
                    "engine": "no-audio",
                    "error": "the recording holds no audio"}
        frames_per_segment = _SEGMENT_SECONDS * rate
        chunks: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        frames_read = 0
        chunk_index = 0
        while True:
            raw = wav.readframes(frames_per_segment)
            if not raw:
                break
            chunk_frames = len(raw) // 2
            frames_read += chunk_frames
            start = chunk_index * _SEGMENT_SECONDS
            end = start + chunk_frames / rate
            chunk_index += 1
            result = _transcribe_pcm(_resample_to_16k(raw, rate))
            if result.get("engine") == "unavailable":
                failed.append({
                    "start": float(start), "end": float(end),
                    "error": str(result.get("error")
                                 or "engine unavailable")})
                continue
            text = str(result.get("text") or "").strip()
            if result.get("partial"):
                failed.append({
                    "start": float(start), "end": float(end),
                    "error": str(result.get("partial_error")
                                 or "transcription stopped part-way")})
            if text:
                chunks.append({"start": float(start),
                               "end": float(end), "text": text})
    total = chunk_index
    if total == 0:
        return {"chunks": [], "failed": [], "total_chunks": 0,
                "engine": "unavailable",
                "error": ("the recording header promises audio but no "
                          "frames could be read — the file looks "
                          "truncated or corrupt")}
    if not chunks and len(failed) == total:
        return {"chunks": [], "failed": failed, "total_chunks": total,
                "engine": "unavailable", "error": failed[0]["error"]}
    return {"chunks": chunks, "failed": failed, "total_chunks": total,
            "engine": "faster-whisper",
            "error": _partial_note(failed, total) if failed else None}

def _transcribe_wav_segments(path: Path) -> dict[str, Any]:
    """Transcribe a WAV file as timestamped segments (Phase 15, 15.3).

    The same 120 s chunking as _transcribe_wav, but each chunk
    keeps its [start, end) window, so the summary pipeline can pin
    every sentence and quote to a timestamp. A chunk that yields
    no text is a gap, not a fabrication — it is reported as one.
    Returns {"segments": [{start, end, text}], "engine", "error",
    "text"}. Engine "unavailable" when faster-whisper cannot run.
    A chunk the engine failed on is named in "failed_chunks" and
    the result is marked partial; it is never silently dropped
    from an otherwise complete-looking transcript.
    """
    result = _transcribe_wav_chunks(path)
    return {"segments": result["chunks"],
            "text": "\n".join(seg["text"] for seg in result["chunks"]),
            "engine": result["engine"], "error": result["error"],
            "partial": bool(result["failed"])
                       and result["engine"] == "faster-whisper",
            "failed_chunks": result["failed"],
            "total_chunks": result["total_chunks"]}


# The video-transcribe seam (W-80): the engine override for
# tests and the field-check runner. None in production (the
# real path is asr.transcribe_file_with_words); tests set a
# fake that returns engine segments without faster-whisper.
_VIDEO_TRANSCRIBE_FN = None

_VIDEO_EXTS = frozenset(
    {".mp4", ".mkv", ".mov", ".webm", ".avi", ".m4v"})


def transcribe_video_segments(path, *, transcribe_fn=None) -> dict:
    """Transcribe a video file's audio into timestamped segments
    (W-80, D-80 path (1)).

    The precondition silence-cut and captions were missing: a
    transcript VYUK made itself from the video file. The engine
    is faster-whisper decoding the file's own audio stream
    (asr.transcribe_file_with_words — no ffmpeg binary, no new
    dependency). ``transcribe_fn`` is the injectable seam
    (tests supply segments); the real path is the asr call.
    Returns {"ok", "segments": [{start, end, text}], "text",
    "engine", "error", "source_path"}. A missing file, a
    non-video file, or an unavailable engine is an honest
    refusal, never a fabricated transcript.
    """
    src = Path(str(path or "").strip())
    if not src.is_file():
        return {"ok": False, "segments": [], "text": "",
                "engine": "unavailable",
                "error": f"no file at {path!r}",
                "source_path": str(path or "")}
    if src.suffix.lower() not in _VIDEO_EXTS:
        return {"ok": False, "segments": [], "text": "",
                "engine": "unavailable",
                "error": (f"{src.name} is not a video file — "
                          "transcribe_video takes .mp4, .mkv, .mov, "
                          ".webm, .avi or .m4v"),
                "source_path": str(src)}
    try:
        fn = transcribe_fn if transcribe_fn is not None \
            else _VIDEO_TRANSCRIBE_FN
        if fn is None:
            from .voice import asr as _asr

            fn = _asr.transcribe_file_with_words
        transcribed = fn(src)
    except Exception as exc:  # noqa: BLE001 — a bad file is an honest refusal
        return {"ok": False, "segments": [], "text": "",
                "engine": "unavailable",
                "error": f"Could not transcribe {src.name}: {exc}",
                "source_path": str(src)}
    if transcribed.get("engine") == "unavailable":
        return {"ok": False, "segments": [], "text": "",
                "engine": "unavailable",
                "error": transcribed.get("error") or "engine unavailable",
                "source_path": str(src)}
    import math as _math

    segments = []
    dropped = 0
    for seg in transcribed.get("segments") or []:
        if not isinstance(seg, dict):
            dropped += 1
            continue
        text = str(seg.get("text") or "").strip()
        try:
            start = float(seg.get("start"))
            end = float(seg.get("end"))
        except (TypeError, ValueError):
            dropped += 1
            continue
        if (not text or not _math.isfinite(start)
                or not _math.isfinite(end)
                or start < 0 or end < start):
            dropped += 1
            continue
        segments.append({"start": start, "end": end,
                         "text": text[:10000]})
        if len(segments) >= 10000:
            break
    segments.sort(key=lambda s: (s["start"], s["end"]))
    if not segments:
        return {"ok": False, "segments": [], "text": "",
                "engine": str(transcribed.get("engine") or ""),
                "error": f"No speech was detected in {src.name}",
                "source_path": str(src),
                "dropped_segments": dropped}
    return {"ok": True, "segments": segments,
            "text": " ".join(s["text"] for s in segments).strip(),
            "engine": str(transcribed.get("engine") or ""),
            "error": None, "source_path": str(src),
            "dropped_segments": dropped,
            "partial": bool(transcribed.get("partial"))}


def summarise_meeting_recording(filename: str = "", *,
                                polish_fn=None,
                                transcribe_fn=None) -> dict:
    """Summarise one meeting recording (Phase 15, 15.3).

    ``filename`` is just the name of a .wav in data/recordings/
    (the _tool_transcribe_audio rule: a path is refused). The
    pipeline is transcript first, summary second: the recording
    is transcribed to timestamped segments, then summarised with
    the §3c D6 shape. A missing engine, a missing file, or a
    non-.wav file is an honest refusal, never a fabricated
    summary. ``transcribe_fn`` is the injectable seam (tests
    supply segments); the real path is _transcribe_wav_segments.
    Returns the summarise_media result dict.
    """
    from .summary import summarise_media

    name = Path(str(filename or "")).name
    if not name:
        return {"ok": False,
                "reason": "give the file name of a recording in the "
                          "recordings folder"}
    if name != str(filename or ""):
        return {"ok": False,
                "reason": "give just the file name, not a path — the "
                          "recording must be in the recordings folder"}
    path = _meeting_dir() / name
    if path.suffix.lower() != ".wav":
        return {"ok": False,
                "reason": f"{name} is not a .wav recording — only .wav "
                          "files from the recordings folder can be summarised"}
    if not path.is_file():
        return {"ok": False,
                "reason": f"No recording named {name} is in the recordings folder"}
    try:
        transcribed = (transcribe_fn(path) if transcribe_fn is not None
                       else _transcribe_wav_segments(path))
    except Exception as exc:  # noqa: BLE001 — a bad file is an honest refusal
        return {"ok": False, "reason": f"Could not transcribe {name}: {exc}"}
    if transcribed.get("engine") == "unavailable":
        return {"ok": False,
                "reason": ("Transcription is unavailable right now: %s. "
                           "The recording %s is still saved."
                           % (transcribed.get("error") or "engine unavailable",
                              name))}
    if transcribed.get("engine") == "no-audio":
        return {"ok": False,
                "reason": f"{name} holds no audio, so there is nothing to summarise"}
    segments = transcribed.get("segments") or []
    if not segments:
        if transcribed.get("partial"):
            return {"ok": False,
                    "reason": ("No speech could be transcribed from "
                               f"{name}. "
                               f"{transcribed.get('error') or ''} "
                               "The recording is still saved.")}
        return {"ok": False,
                "reason": f"No speech was detected in {name}"}
    duration = max((seg.get("end") or 0) for seg in segments)
    summary = summarise_media(
        segments,
        source={"kind": "recording",
                "location": "transcript of %s (data/recordings/)" % name,
                "caption_kind": ""},
        title=name, duration_s=duration,
        engine=str(transcribed.get("engine") or ""),
        model="faster-whisper small", polish_fn=polish_fn)
    if transcribed.get("partial") and isinstance(summary, dict):
        summary["partial_transcript"] = True
        summary["partial_note"] = str(transcribed.get("error") or "")
    return summary


def _transcribe_wav(path: Path) -> dict[str, Any]:
    """Transcribe a WAV file in 120 s segments via asr.py.

    Returns {"text", "engine", "error"} — engine is "faster-whisper"
    on success, "unavailable" when the engine cannot run (with the
    first error), or "no-audio" when the file holds no frames.
    Nothing is fabricated: an unavailable engine yields empty text
    and the error, never a made-up transcript. When some chunks
    fail and others succeed the result is partial: "partial" is
    True, "failed_chunks" names the missing ranges, and "error"
    carries the plain partial note for the caller to surface.
    """
    result = _transcribe_wav_chunks(path)
    return {"text": "\n".join(seg["text"] for seg in result["chunks"]),
            "engine": result["engine"], "error": result["error"],
            "partial": bool(result["failed"])
                       and result["engine"] == "faster-whisper",
            "failed_chunks": result["failed"],
            "total_chunks": result["total_chunks"]}


class _SoundDeviceBackend:
    """The real mic backend: one sounddevice InputStream, 16 kHz.

    sounddevice is already declared (requirements.txt:6); the import
    is lazy so this module loads where sounddevice is absent, and a
    missing backend fails closed with an honest message instead of
    a crash. No second mic loop is built — this IS the tree's mic
    path shape (same rate, same device default as record_audio).
    """

    def __init__(self) -> None:
        self._stream = None
        self._on_chunk = None
        self._overflows = 0

    def open(self, on_chunk) -> None:
        try:
            import sounddevice as sd
        except Exception as exc:  # noqa: BLE001 — absent dep fails closed
            raise RuntimeError(
                "sounddevice is not available on this machine, so the "
                "microphone cannot be opened for the meeting"
            ) from exc
        self._on_chunk = on_chunk

        def _callback(indata, frames, time_info, status):  # noqa: ANN001, ANN202
            if status is not None and getattr(status, "input_overflow", False):
                self._overflows += 1
            if self._on_chunk is not None:
                self._on_chunk(bytes(indata))

        self._stream = sd.InputStream(
            samplerate=_SAMPLE_RATE,
            channels=1,
            dtype="int16",
            blocksize=1600,  # 100 ms callbacks at 16 kHz
            callback=_callback,
        )
        self._stream.start()

    def close(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:  # noqa: BLE001 — stop is best-effort
                pass
            try:
                stream.close()
            except Exception:  # noqa: BLE001 — close is best-effort
                pass

    @property
    def overflows(self) -> int:
        return self._overflows


# Test seam (mirrors skills_media_audio.set_volume_backend): the
# suite/prover inject a fake backend that feeds synthetic PCM, so
# the whole pipeline runs on a machine with no mic. Production
# always uses the real sounddevice backend unless a test sets one.
_CAPTURE_BACKEND: Any = None


def set_capture_backend(backend: Any) -> None:
    """Inject a capture backend (tests only); None restores the real one."""
    global _CAPTURE_BACKEND  # noqa: PLW0603 — the seam is the point
    _CAPTURE_BACKEND = backend


def reset_seams() -> None:
    """Restore the production capture backend (suite/prover tearDown)."""
    set_capture_backend(None)
    set_translate_fn(None)
    set_speak_fn(None)


class MeetingSession:
    """One live meeting: idle -> recording -> (stop) -> idle.

    A single session at a time — starting while one is recording
    refuses honestly. The WAV is streamed to disk per callback;
    nothing but a small buffer is ever held in RAM.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = "idle"
        self._title = ""
        self._started_wall: str | None = None
        self._started_mono: float | None = None
        self._wav_path: Path | None = None
        self._wav: Any = None
        self._frames = 0
        self._cap_reached = False
        self._backend: Any = None
        # System-audio track (GAPS-20, D-10): a second WAV fed by
        # the loopback session. None when the meeting is mic-only.
        self._system_wav_path: Path | None = None
        self._system_wav: Any = None
        self._system_frames = 0
        self._system_cap_reached = False
        self._system_device: str | None = None
        self._system_backend: str | None = None
        self._last_result: dict[str, Any] | None = None
        # Build Phase 4 (live layer): the rolling transcript store
        # (fresh per meeting), the 60 s live-transcription thread,
        # and the per-track PCM buffers it drains. The buffers hold
        # at most one chunk per track; the WAV on disk stays the
        # authoritative recording.
        self._live = meeting_live.LiveTranscript()
        self._live_engine_error: str | None = None
        self._live_thread: Any = None
        self._live_stop: Any = None
        self._live_mic_buf = bytearray()
        self._live_sys_buf = bytearray()
        self._live_mic_offset = 0
        self._live_sys_offset = 0
        # Phase 16 (16d): live translation. The chunk length is a
        # per-session parameter (60 s by default, 15 s in
        # translation mode); the pair is {"source", "target",
        # "speak"} with locale codes from the 9-language table,
        # or None when translation is off. A failed translate
        # stops translation for the rest of the meeting (one
        # honest line, transcription continues — D6); the
        # stop-time pass retries.
        self._live_chunk_seconds = _LIVE_CHUNK_SECONDS
        self._live_chunk_bytes = _LIVE_CHUNK_BYTES
        self._translation: dict | None = None
        self._translating = False
        self._translation_broken = False
        self._live_translation_error: str | None = None
        self._live_last_translate_ms: float | None = None

    # -- state ---------------------------------------------------------
    @property
    def state(self) -> str:
        return self._state

    def status(self) -> dict[str, Any]:
        """Current state for meeting_status (read-only, no side effect)."""
        elapsed = None
        if self._started_mono is not None and self._state == "recording":
            elapsed = time.monotonic() - self._started_mono
        return {
            "state": self._state,
            "title": self._title,
            "started_at": self._started_wall,
            "elapsed_s": elapsed,
            "wav_path": str(self._wav_path) if self._wav_path else None,
            "frames": self._frames,
            "cap_reached": self._cap_reached,
            "system_wav_path": (str(self._system_wav_path)
                                if self._system_wav_path else None),
            "system_frames": self._system_frames,
            "system_cap_reached": self._system_cap_reached,
            "system_device": self._system_device,
            "system_backend": self._system_backend,
            # Build Phase 4: live transcript so far (read-only).
            "live_segment_count": self._live.segment_count,
            "live_action_item_count": len(self._live.live_action_items()),
            "live_engine_error": self._live_engine_error,
            # Phase 16 (16d): live translation state (read-only).
            "translation_source": (self._translation or {}).get("source"),
            "translation_target": (self._translation or {}).get("target"),
            "translation_speak": bool(
                (self._translation or {}).get("speak")),
            "live_translation_error": self._live_translation_error,
            "live_translated_segment_count": (
                self._live.translated_segment_count),
            "live_chunk_seconds": self._live_chunk_seconds,
            "live_last_translate_ms": self._live_last_translate_ms,
        }

    # -- live layer (Build Phase 4) ------------------------------------
    @property
    def live(self) -> meeting_live.LiveTranscript:
        """The rolling live transcript store for this meeting."""
        return self._live

    def ingest_segment(self, text: str, source: str = "microphone",
                       offset_s: float | None = None,
                       segment_id: str | None = None) -> bool:
        """Append one transcribed segment to the live transcript.

        The seam the live thread (and tests) use; a segment is
        only added once (see ``meeting_live.LiveTranscript``).
        """
        return self._live.append(text, source=source, offset_s=offset_s,
                                 segment_id=segment_id)

    def live_action_items(self) -> list[str]:
        """Candidate action items mentioned so far (same extractor
        as the final notes — see ``meeting_live``)."""
        return self._live.live_action_items()

    def ask_live(self, question: str) -> str:
        """Mid-meeting Q&A, grounded in the transcript so far."""
        return meeting_live.answer_question(
            question, live=self._live,
            running=self._state == "recording",
            engine_error=self._live_engine_error)

    # -- live translation (Phase 16, 16d) ---------------------------
    def set_translation(self, source: str, target: str
                        ) -> tuple[bool, str]:
        """Choose the translation pair for this meeting (D1 — the
        pair is chosen once, at meeting start). Works while a
        meeting is recording (takes effect live, 15 s chunks) or
        before one starts (applies to the next meeting). Spoken
        translation is off by default (D4 — shown, not spoken).
        The pair is per-meeting: stop() clears it."""
        src = _resolve_language(source)
        if src is None:
            return False, (
                "I can't translate from '%s' — I don't know that "
                "language. I can translate between: %s."
                % (source, _language_names()))
        dst = _resolve_language(target)
        if dst is None:
            return False, (
                "I can't translate into '%s' — I don't know that "
                "language. I can translate between: %s."
                % (target, _language_names()))
        if src.code == dst.code:
            return False, (
                "The source and target are the same language "
                "(%s) — tell me two different ones."
                % src.display)
        self._translation = {"source": src.code, "target": dst.code,
                             "speak": False}
        self._translating = True
        self._translation_broken = False
        self._live_translation_error = None
        self._live_chunk_seconds = _TRANSLATION_CHUNK_SECONDS
        self._live_chunk_bytes = (_TRANSLATION_CHUNK_SECONDS
                                  * _SAMPLE_RATE * 2)
        if self._state == "recording":
            return True, (
                "Translating this meeting from %s to %s — chunks "
                "are 15 seconds now, so translations land about "
                "15 to 20 seconds after the words. They are shown, "
                "not spoken — say 'speak the translation' to hear "
                "them." % (src.display, dst.display))
        return True, (
            "Translation set for the next meeting: %s to %s. Start "
            "a meeting and it will translate as people talk."
            % (src.display, dst.display))

    def stop_translation(self) -> str:
        """Stop translating live; the live transcript keeps the
        translations shown so far, and chunks go back to 60 s.
        The pair stays for the stop-time pass, which still fills
        the gaps — only stop() clears it."""
        if self._translation is None:
            return "Translation isn't on for this meeting."
        self._translating = False
        self._translation_broken = False
        self._live_chunk_seconds = _LIVE_CHUNK_SECONDS
        self._live_chunk_bytes = _LIVE_CHUNK_BYTES
        return ("Translation stopped — the live transcript keeps "
                "the translations shown so far, and chunks go back "
                "to 60 seconds. The stop-time pass will still fill "
                "in the missing translations when you stop the "
                "meeting.")

    def set_translation_speaking(self, on: bool) -> str:
        """Turn spoken translation on/off (D4 — opt-in, system-audio
        track only; the user's own mic track is never spoken back)."""
        pair = self._translation
        if pair is None:
            return ("Translation isn't on — start it first, then I "
                    "can speak the translation.")
        if not self._translating:
            return ("Translation is paused for this meeting — start "
                    "it again first, then I can speak the "
                    "translation.")
        pair["speak"] = bool(on)
        if on:
            return ("I'll speak the translation aloud — the other "
                    "side's words only (system audio), in the target "
                    "language. Your own mic track is never spoken "
                    "back.")
        return ("Spoken translation off — translations are shown, "
                "not spoken.")

    def translation_status_sentence(self) -> str:
        """One-line translation state for the translate_meeting tool."""
        pair = self._translation
        if pair is None:
            if self._state == "recording":
                return ("Translation isn't on for this meeting — say "
                        "'translate this meeting from X to Y' to "
                        "start it.")
            return ("Translation isn't on — and no meeting is "
                    "recording. Start a meeting, then say 'translate "
                    "this meeting from X to Y'.")
        from . import languages as _languages

        src = _languages.language_by_code(pair["source"])
        dst = _languages.language_by_code(pair["target"])
        src_name = src.display if src else pair["source"]
        dst_name = dst.display if dst else pair["target"]
        if not self._translating:
            return ("Translation is paused for this meeting (%s to "
                    "%s) — %d segment(s) translated so far. Say "
                    "'start' to resume it."
                    % (src_name, dst_name,
                       self._live.translated_segment_count))
        line = ("Translating from %s to %s — %d-second chunks, "
                "%s. %d segment(s) translated so far."
                % (src_name, dst_name, self._live_chunk_seconds,
                   ("spoken for the system-audio track"
                    if pair.get("speak") else "shown, not spoken"),
                   self._live.translated_segment_count))
        if self._live_translation_error:
            line += (" Translation stopped: %s"
                     % self._live_translation_error)
        return line

    def _translate_live_segment(self, segment_id: str, text: str,
                                source: str) -> None:
        """Translate one live segment and attach it (the live call
        site, plan section 4b). Only SPOKEN SENTENCES go to Gemini
        — the timeline itself is never an input. A failed translate
        stops translation for the rest of the meeting with one
        honest line (D6); transcription continues, and the
        stop-time pass retries. Never raises."""
        pair = self._translation
        if pair is None or not self._translating or \
                self._translation_broken:
            return
        from . import languages as _languages

        src = _languages.language_by_code(pair["source"])
        dst = _languages.language_by_code(pair["target"])
        src_name = src.display if src else pair["source"]
        dst_name = dst.display if dst else pair["target"]
        translated, error, ms = _translate_one_text(
            text, src_name, dst_name)
        if error is not None or not translated:
            self._translation_broken = True
            self._live_translation_error = (
                error or "the translation came back empty")
            return
        self._live_last_translate_ms = ms
        self._live.set_translation(segment_id, translated)
        if pair.get("speak") and source == "system audio":
            ok, speak_error = _speak_translation(
                translated, pair["target"], dst.voice if dst else None)
            if not ok:
                pair["speak"] = False
                self._live_translation_error = (
                    "Spoken translation stopped: %s — shown "
                    "translations continue."
                    % (speak_error or "the voice could not speak"))

    def _live_loop(self) -> None:
        """Background live transcription: every chunk of audio per
        track is transcribed via the same on-device engine the
        stop-time pass uses, and the text lands in the live
        transcript. The chunk is 60 s by default, 15 s in
        translation mode (Phase 16, 16d). Best-effort by design:
        an unavailable engine stops the live thread (and is
        recorded honestly) while the meeting keeps recording —
        the stop-time pass retries and reports the same error.
        Never raises."""
        stop_event = self._live_stop
        while stop_event is not None and not stop_event.is_set():
            stop_event.wait(0.25)
            for source, attr in (("microphone", "_live_mic_buf"),
                                 ("system audio", "_live_sys_buf")):
                with self._lock:
                    chunk_seconds = self._live_chunk_seconds
                    chunk_bytes = self._live_chunk_bytes
                    buf = getattr(self, attr)
                    if len(buf) < chunk_bytes:
                        continue
                    chunk = bytes(buf[:chunk_bytes])
                    del buf[:chunk_bytes]
                    if source == "microphone":
                        offset = self._live_mic_offset
                        self._live_mic_offset += chunk_seconds
                    else:
                        offset = self._live_sys_offset
                        self._live_sys_offset += chunk_seconds
                # Phase 16 (16d): pin Whisper to the pair's source
                # language while translation is on; auto-detect
                # otherwise, exactly as before.
                language = None
                pair = self._translation
                if pair is not None and self._translating:
                    from . import languages as _languages

                    language = _languages.whisper_language_for_locale(
                        pair["source"])
                try:
                    # The pinned-language call only in translation
                    # mode — the default path keeps the old one-arg
                    # call shape, so existing fakes/provers that
                    # patch _transcribe_pcm keep working untouched.
                    if language is None:
                        result = _transcribe_pcm(chunk)
                    else:
                        result = _transcribe_pcm(
                            chunk, language=language)
                except Exception as exc:  # noqa: BLE001 — live
                    # transcription must never break the recording
                    self._live_engine_error = (
                        f"live transcription failed: {exc}")
                    return
                if result.get("engine") == "unavailable":
                    self._live_engine_error = str(
                        result.get("error") or "engine unavailable")
                    return
                text = str(result.get("text") or "").strip()
                if text:
                    segment_id = f"live-{source}-{offset}"
                    self.ingest_segment(
                        text, source=source, offset_s=offset,
                        segment_id=segment_id)
                    # Phase 16 (16d): the live translate call site
                    # — one Gemini call per chunk, original +
                    # translation kept side by side.
                    self._translate_live_segment(segment_id, text,
                                                 source)

    def _start_live_thread(self) -> None:
        """(Re)start the live-transcription thread for this meeting."""
        old_thread, self._live_thread = self._live_thread, None
        if old_thread is not None and old_thread.is_alive():
            try:
                if self._live_stop is not None:
                    self._live_stop.set()
                old_thread.join(timeout=2)
            except Exception:  # noqa: BLE001 — defensive only
                pass
        self._live = meeting_live.LiveTranscript()
        self._live_engine_error = None
        self._live_mic_buf = bytearray()
        self._live_sys_buf = bytearray()
        self._live_mic_offset = 0
        self._live_sys_offset = 0
        # Phase 16 (16d): a new meeting starts at the 60 s chunk
        # unless a pair was already set for it (set_translation
        # before start), in which case it starts at 15 s. The
        # failure flags reset per meeting; the pair itself is
        # per-meeting and stop() clears it.
        if self._translation is not None and self._translating:
            self._live_chunk_seconds = _TRANSLATION_CHUNK_SECONDS
            self._live_chunk_bytes = (_TRANSLATION_CHUNK_SECONDS
                                      * _SAMPLE_RATE * 2)
        else:
            self._live_chunk_seconds = _LIVE_CHUNK_SECONDS
            self._live_chunk_bytes = _LIVE_CHUNK_BYTES
        self._translation_broken = False
        self._live_translation_error = None
        self._live_last_translate_ms = None
        self._live_stop = threading.Event()
        thread = threading.Thread(target=self._live_loop, daemon=True,
                                  name="vyuk-meeting-live")
        self._live_thread = thread
        try:
            thread.start()
        except Exception as exc:  # noqa: BLE001 — a thread that
            # cannot start only loses the live layer, never the
            # recording; the stop-time pass still transcribes.
            self._live_engine_error = (
                f"live transcription could not start: {exc}")
            self._live_thread = None

    def _stop_live_thread(self) -> None:
        """Stop the live thread (called first in ``stop()``)."""
        if self._live_stop is not None:
            try:
                self._live_stop.set()
            except Exception:  # noqa: BLE001 — best-effort
                pass
        thread, self._live_thread = self._live_thread, None
        if thread is not None:
            try:
                thread.join(timeout=5)
            except Exception:  # noqa: BLE001 — best-effort
                pass

    # -- capture -------------------------------------------------------
    def _on_audio(self, pcm_bytes: bytes) -> None:
        """One audio callback: stream the chunk straight to the WAV."""
        with self._lock:
            if self._wav is None or self._cap_reached:
                return
            self._wav.writeframes(pcm_bytes)
            self._frames += len(pcm_bytes) // 2
            if self._frames >= _MAX_MEETING_SECONDS * _SAMPLE_RATE:
                self._cap_reached = True
            # Build Phase 4: the live thread drains this buffer in
            # 60 s chunks; it never holds more than one chunk past
            # the WAV write, and the WAV stays authoritative.
            self._live_mic_buf += pcm_bytes

    def _on_system_audio(self, pcm_bytes: bytes) -> None:
        """One loopback callback: stream the converted chunk
        straight to the system WAV (16 kHz mono int16, the same
        shape as the mic WAV, so _transcribe_wav handles it
        unchanged). The 4-hour cap applies here too."""
        with self._lock:
            if self._system_wav is None or self._system_cap_reached:
                return
            self._system_wav.writeframes(pcm_bytes)
            self._system_frames += len(pcm_bytes) // 2
            if self._system_frames >= _MAX_MEETING_SECONDS * _SAMPLE_RATE:
                self._system_cap_reached = True
            # Build Phase 4: same live buffer as the mic track.
            self._live_sys_buf += pcm_bytes

    def start(self, title: str = "", system_audio: str = "") -> tuple[bool, str]:
        """Start recording — explicit per-session say-so only.

        The start_meeting tool call IS the say-so; the capture guard
        adds the durable-grant-or-ask on top, and a Settings-off mic
        or a denylisted foreground window refuses before any audio
        is touched. ``system_audio`` (GAPS-20, D-10) is an extra
        explicit opt-in: a device name (or "default") opens the
        system-audio loopback track alongside the mic, gated by
        ensure_capture_allowed("system_audio"); empty means mic
        only. Both guards are checked before any audio is touched,
        and a failed system track tears the mic down too — there
        is no half-started meeting.
        """
        if self._state == "recording":
            return False, (
                f"A meeting is already recording"
                f"{f' ({self._title!r})' if self._title else ''} "
                f"since {self._started_wall}; stop it before starting another."
            )
        allowed, message = capture_guard.ensure_capture_allowed("microphone")
        if not allowed:
            return False, message
        want_system = bool(str(system_audio or "").strip())
        if want_system:
            allowed, message = capture_guard.ensure_capture_allowed("system_audio")
            if not allowed:
                return False, message
        wav_path = _meeting_path()
        try:
            wav = wave.open(str(wav_path), "wb")
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(_SAMPLE_RATE)
        except OSError as exc:
            return False, f"Could not open the meeting recording file: {exc}"
        self._wav = wav
        self._wav_path = wav_path
        self._frames = 0
        self._cap_reached = False
        capture_guard.note_capture_started("microphone")
        backend = _CAPTURE_BACKEND if _CAPTURE_BACKEND is not None else _SoundDeviceBackend()
        try:
            backend.open(self._on_audio)
        except Exception as exc:  # noqa: BLE001 — a dead mic fails closed
            self._wav.close()
            self._wav = None
            capture_guard.note_capture_ended("microphone")
            try:
                wav_path.unlink()
            except OSError:
                pass
            return False, (
                f"Could not open the microphone for the meeting: {exc}. "
                "No audio was captured."
            )
        self._backend = backend
        # System track second: the mic is open, so a failure here
        # tears it down (no half-started meeting).
        system_wav = None
        system_wav_path = None
        if want_system:
            system_wav_path = _meeting_system_path(wav_path)
            try:
                system_wav = wave.open(str(system_wav_path), "wb")
                system_wav.setnchannels(1)
                system_wav.setsampwidth(2)
                system_wav.setframerate(_SAMPLE_RATE)
            except OSError as exc:
                backend.close()
                self._backend = None
                self._wav.close()
                self._wav = None
                capture_guard.note_capture_ended("microphone")
                try:
                    wav_path.unlink()
                except OSError:
                    pass
                return False, (
                    "Could not open the system-audio recording file: "
                    f"{exc}. No audio was captured."
                )
            self._system_wav = system_wav
            self._system_wav_path = system_wav_path
            self._system_frames = 0
            self._system_cap_reached = False
            capture_guard.note_capture_started("system_audio")
            ok, info = loopback.start_capture(
                device=str(system_audio).strip(),
                on_frame=self._on_system_audio)
            if not ok:
                loopback.reset_capture()
                self._system_wav.close()
                self._system_wav = None
                self._system_wav_path = None
                capture_guard.note_capture_ended("system_audio")
                backend.close()
                self._backend = None
                self._wav.close()
                self._wav = None
                capture_guard.note_capture_ended("microphone")
                try:
                    wav_path.unlink()
                except OSError:
                    pass
                try:
                    system_wav_path.unlink()
                except OSError:
                    pass
                return False, (
                    "Could not open system audio for the meeting: "
                    f"{info}. No audio was captured."
                )
            if isinstance(info, dict):
                self._system_device = str(info.get("device") or system_audio)
                self._system_backend = str(info.get("backend") or "")
        self._title = str(title or "").strip()
        self._started_wall = datetime.now().isoformat(timespec="seconds")
        self._started_mono = time.monotonic()
        self._state = "recording"
        # Build Phase 4: fresh live transcript + live thread.
        self._start_live_thread()
        message = (
            f"Recording the meeting"
            f"{f' ({self._title!r})' if self._title else ''} — the "
            "recording indicator is on. Say 'stop meeting' or run "
            "stop_meeting to finish and get the notes. Nothing leaves "
            "this machine."
        )
        if want_system:
            message += (
                f" System audio is also being captured from "
                f"{self._system_device} ({self._system_backend})."
            )
        return True, message

    def stop(self) -> tuple[bool, dict[str, Any]]:
        """Stop, transcribe, produce notes — one action.

        The indicator stays live until the notes are written (the
        meeting is still being handled), then ends. The result is
        always honest: an unavailable engine yields the recording's
        path and the error, never a fabricated transcript.
        """
        if self._state != "recording":
            return False, {"error": "No meeting is recording right now."}
        # Build Phase 4: stop the live thread first — no segment
        # lands after the recording ends. A partial final chunk
        # (< 60 s) is NOT live-transcribed here; the full-WAV
        # pass below covers it, and the reconcile makes the live
        # store match it exactly.
        self._stop_live_thread()
        # Phase 16 (16d): the pair is per-meeting — capture it for
        # the stop-time re-translate below, then clear it so the
        # next meeting does not silently translate.
        translation = self._translation
        self._translation = None
        self._translating = False
        self._live_chunk_seconds = _LIVE_CHUNK_SECONDS
        self._live_chunk_bytes = _LIVE_CHUNK_BYTES
        backend, self._backend = self._backend, None
        if backend is not None:
            try:
                backend.close()
            except Exception:  # noqa: BLE001 — close is best-effort
                pass
        with self._lock:
            wav, self._wav = self._wav, None
            if wav is not None:
                wav.close()
        # System track teardown (GAPS-20, D-10): stop the loopback
        # session first so no frames arrive after the WAV closes,
        # then close the system WAV. This runs before every return
        # below, so a stopped meeting never leaves a live capture.
        system_stop = loopback.stop_capture()
        with self._lock:
            system_wav, self._system_wav = self._system_wav, None
            if system_wav is not None:
                system_wav.close()
        system_wav_path = self._system_wav_path
        system_frames = self._system_frames
        system_cap_reached = self._system_cap_reached
        system_backend = self._system_backend
        system_device = self._system_device
        had_system = system_wav_path is not None
        if isinstance(system_stop, dict) and system_stop.get("reason"):
            # The session's own end reason (cap / backend ended)
            # outranks the WAV's local cap flag when they disagree.
            if system_stop["reason"] in ("seconds cap reached",
                                         "frames cap reached"):
                system_cap_reached = True

        def _end_indicators():
            capture_guard.note_capture_ended("microphone")
            if had_system:
                capture_guard.note_capture_ended("system_audio")

        wav_path = self._wav_path
        title = self._title
        started_wall = self._started_wall
        elapsed = (
            time.monotonic() - self._started_mono
            if self._started_mono is not None
            else None
        )
        overflows = 0
        if backend is not None:
            overflows = int(getattr(backend, "overflows", 0) or 0)
        self._state = "idle"
        # Idle carries no stale recording identity — the finished
        # meeting's details live in last_result, not in the session.
        self._started_wall = None
        self._started_mono = None
        self._wav_path = None
        self._title = ""
        self._frames = 0
        self._cap_reached = False
        # Phase 16 (16c): the meeting lands in the timeline
        # (title + duration only — never the transcript) when
        # recording is opted in; otherwise the meeting is
        # invisible to the by-date query, and the query says so.
        # Never breaks the stop.
        try:
            from . import senses_log as _senses_log

            if _senses_log.timeline_opt_in() and title:
                minutes = int(round((elapsed or 0) / 60.0))
                _senses_log.append_timeline_event(
                    "meeting",
                    "meeting: %s%s" % (
                        title,
                        " (%d min)" % minutes if minutes else ""),
                    ts=started_wall,
                    duration_s=elapsed)
        except Exception:  # noqa: BLE001 — timeline never breaks stop
            pass
        self._system_wav_path = None
        self._system_frames = 0
        self._system_cap_reached = False
        self._system_device = None
        self._system_backend = None
        result: dict[str, Any] = {
            "title": title,
            "started_at": started_wall,
            "elapsed_s": elapsed,
            "wav_path": str(wav_path) if wav_path else None,
            "cap_reached": self._cap_reached,
            "overflows": overflows,
            "transcript_path": None,
            "notes_path": None,
            "transcript": "",
            "notes": None,
            "error": None,
            "system_wav_path": (str(system_wav_path)
                                if system_wav_path else None),
            "system_frames": system_frames,
            "system_cap_reached": system_cap_reached,
            "system_backend": system_backend,
            "system_device": system_device,
            "system_transcript_path": None,
            "system_transcript": "",
            "system_error": None,
        }
        if wav_path is None:
            result["error"] = "The recording file was lost before stopping."
            self._last_result = result
            _end_indicators()
            return True, result
        # A4-filestat: the recording is re-read after the write — its
        # byte size rides the success line, never a bare "saved".
        try:
            result["wav_bytes"] = wav_path.stat().st_size
        except OSError:
            result["wav_bytes"] = None
        stem = wav_path.stem
        transcript_path = wav_path.with_suffix(".txt")
        notes_path = wav_path.with_name(f"{stem}_notes.json")
        result["transcript_path"] = str(transcript_path)
        result["notes_path"] = str(notes_path)
        try:
            transcribed = _transcribe_wav(wav_path)
        except Exception as exc:  # noqa: BLE001 — transcription never leaks a recording state
            transcribed = {
                "text": "",
                "engine": "unavailable",
                "error": f"transcription failed: {exc}",
            }
        if transcribed.get("engine") == "unavailable":
            result["error"] = str(transcribed.get("error") or "engine unavailable")
            transcript_path.write_text(
                "Meeting transcript — unavailable.\n\n"
                f"{_NO_DIARISATION}\n\n"
                f"Transcription could not run: {result['error']}\n"
                "The audio recording was saved; run transcribe_audio on it "
                "once the transcription engine is available.\n",
                encoding="utf-8",
            )
            self._last_result = result
            _end_indicators()
            return True, result
        if transcribed.get("engine") == "no-audio":
            result["error"] = "No audio was captured in the meeting."
            transcript_path.write_text(
                "Meeting transcript — no audio.\n\n"
                f"{_NO_DIARISATION}\n\n"
                "The recording holds no audio frames.\n",
                encoding="utf-8",
            )
            self._last_result = result
            _end_indicators()
            return True, result
        text = str(transcribed.get("text") or "")
        # System track (GAPS-20, D-10): transcribe the system WAV
        # alongside the mic WAV. A system transcription failure
        # never fails the stop — the mic notes still land, and the
        # failure is recorded in the result + the combined text.
        system_text = ""
        system_error = None
        if system_wav_path is not None:
            try:
                result["system_wav_bytes"] = system_wav_path.stat().st_size
            except OSError:
                result["system_wav_bytes"] = None
            system_transcript_path = system_wav_path.with_suffix(".txt")
            result["system_transcript_path"] = str(system_transcript_path)
            try:
                sys_transcribed = _transcribe_wav(system_wav_path)
            except Exception as exc:  # noqa: BLE001 — transcription never leaks a recording state
                sys_transcribed = {
                    "text": "",
                    "engine": "unavailable",
                    "error": f"transcription failed: {exc}",
                }
            if sys_transcribed.get("engine") == "unavailable":
                system_error = str(sys_transcribed.get("error")
                                   or "engine unavailable")
                system_transcript_path.write_text(
                    "Meeting transcript (system audio) — unavailable.\n\n"
                    f"{_NO_DIARISATION_TWO_TRACK}\n\n"
                    f"Transcription could not run: {system_error}\n"
                    "The system-audio recording was saved; run "
                    "transcribe_audio on it once the transcription "
                    "engine is available.\n",
                    encoding="utf-8",
                )
            elif sys_transcribed.get("engine") == "no-audio":
                system_transcript_path.write_text(
                    "Meeting transcript (system audio) — no audio.\n\n"
                    f"{_NO_DIARISATION_TWO_TRACK}\n\n"
                    "The system-audio recording holds no audio frames.\n",
                    encoding="utf-8",
                )
            else:
                system_text = str(sys_transcribed.get("text") or "")
                system_transcript_path.write_text(
                    f"Meeting transcript (system audio) — "
                    f"{started_wall or ''}\n\n"
                    f"{_NO_DIARISATION_TWO_TRACK}\n\n"
                    f"{system_text}\n",
                    encoding="utf-8",
                )
            try:
                result["system_transcript_bytes"] = (
                    system_transcript_path.stat().st_size)
            except OSError:
                result["system_transcript_bytes"] = None
            result["system_transcript"] = system_text
            result["system_error"] = system_error
        # The transcript the notes are built from: the mic text
        # alone when there is no system track (identical to before),
        # else the two source-labelled sections.
        if system_wav_path is not None:
            combined = "[microphone]\n" + text
            if system_error is not None:
                combined += ("\n\n[system audio]\n(transcription "
                             f"unavailable: {system_error})")
            elif system_text:
                combined += "\n\n[system audio]\n" + system_text
            else:
                combined += ("\n\n[system audio]\n(no system audio "
                             "was captured.)")
            diarisation_note = _NO_DIARISATION_TWO_TRACK
        else:
            combined = text
            diarisation_note = _NO_DIARISATION
        partial_notes = []
        if transcribed.get("partial"):
            partial_notes.append(str(transcribed.get("error") or ""))
        if system_wav_path is not None and \
                sys_transcribed.get("partial"):
            partial_notes.append(
                "System audio: "
                + str(sys_transcribed.get("error") or ""))
        partial_notes = [note for note in partial_notes if note]
        if partial_notes:
            result["partial_transcript"] = True
            result["partial_note"] = " ".join(partial_notes)
        result["transcript"] = combined
        # Build Phase 4: reconcile the live store with the
        # authoritative full transcript, then build the notes
        # from that same text with the same extractor — so the
        # live action items shown during the meeting and the
        # final notes agree exactly. The live segment count is
        # taken BEFORE the reconcile (segments that actually
        # arrived live); the live action items AFTER it (so
        # they are the final notes' items, by construction).
        live_segments_during = self._live.segment_count
        self._live.set_final_transcript(combined)
        result["live_segment_count"] = live_segments_during
        result["live_action_items"] = self._live.live_action_items()
        result["live_engine_error"] = self._live_engine_error
        # Phase 16 (16d): the stop-time re-translate (D3). Live
        # translations stand — they are the record of what was
        # shown; only segments WITHOUT a live translation are
        # translated here (the offline gap, the partial final
        # chunk, segments that arrived after translation was
        # turned off). A failed re-translate is recorded, never
        # faked, and the meeting still lands.
        result["translation_source"] = (
            (translation or {}).get("source"))
        result["translation_target"] = (
            (translation or {}).get("target"))
        if translation is not None:
            from . import languages as _languages

            src_entry = _languages.language_by_code(
                translation["source"])
            dst_entry = _languages.language_by_code(
                translation["target"])
            src_name = (src_entry.display if src_entry
                        else translation["source"])
            dst_name = (dst_entry.display if dst_entry
                        else translation["target"])
            pending = [(seg["seq"], seg["text"])
                       for seg in self._live.segments
                       if not seg.get("translated")]
            if pending:
                translations, terror, _ms = _translate_many(
                    [text for _seq, text in pending],
                    src_name, dst_name)
                if terror is not None:
                    result["translation_error"] = terror
                elif translations:
                    for (seq, _text), tr in zip(pending,
                                                translations):
                        self._live.set_translation_by_seq(seq, tr)
            result["live_translated_segment_count"] = (
                self._live.translated_segment_count)
            result["translation_error"] = result.get(
                "translation_error") or self._live_translation_error
        # The transcript file carries both languages when
        # translation was on (D-16D-2); the notes input stays the
        # originals (result["transcript"] above).
        file_text = (self._live.transcript_bilingual_text()
                     if translation is not None else combined)
        result["transcript_bilingual"] = (
            file_text if translation is not None else None)
        partial_header = (
            "\n".join(partial_notes) + "\n\n" if partial_notes else "")
        transcript_path.write_text(
            f"Meeting transcript — {started_wall or ''}\n\n"
            f"{diarisation_note}\n\n"
            f"{partial_header}"
            f"{file_text}\n",
            encoding="utf-8",
        )
        # The gate is honest: opt_in because the user explicitly
        # started this meeting, indicator_on because the recording
        # indicator is still live at this point (it ends below).
        gate = MeetingGate(opt_in=True, indicator_on=True)
        notes, notes_error = produce_meeting_notes(
            self._live.transcript_text(), gate)
        if notes_error is not None:
            result["error"] = f"Notes could not be produced: {notes_error}"
            self._last_result = result
            _end_indicators()
            return True, result
        result["notes"] = notes
        notes_path.write_text(
            json.dumps(notes, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        # A4-filestat (continued): the transcript + notes files are
        # re-read after their writes too.
        try:
            result["transcript_bytes"] = transcript_path.stat().st_size
        except OSError:
            result["transcript_bytes"] = None
        try:
            result["notes_bytes"] = notes_path.stat().st_size
        except OSError:
            result["notes_bytes"] = None
        self._last_result = result
        _end_indicators()
        return True, result

    @property
    def last_result(self) -> dict[str, Any] | None:
        return self._last_result


_SESSION = MeetingSession()


def get_session() -> MeetingSession:
    """The live meeting session (one at a time)."""
    return _SESSION


# -- funnel handlers ---------------------------------------------------

@_funnel_only_fn
def _tool_start_meeting(title: str = "", system_audio: str = "") -> str:
    ok, message = get_session().start(title, system_audio=system_audio)
    return message


@_funnel_only_fn
def _tool_stop_meeting() -> str:
    ok, result = get_session().stop()
    if not ok:
        return str(result.get("error") or "No meeting is recording right now.")
    lines = []
    title = result.get("title") or "the meeting"
    elapsed = result.get("elapsed_s")
    elapsed_s = f"{elapsed:.0f} seconds" if isinstance(elapsed, (int, float)) else "unknown length"
    lines.append(f"Meeting {title!r} stopped after {elapsed_s}.")
    if result.get("cap_reached"):
        lines.append(
            "It hit the 4-hour recording cap — the audio after the cap "
            "was not recorded."
        )
    if int(result.get("overflows") or 0) > 0:
        lines.append(
            f"The microphone dropped {result['overflows']} audio buffer(s) "
            "during the meeting, so there may be small gaps in the recording."
        )
    lines.append(f"Recording saved at {result.get('wav_path')}.")
    if isinstance(result.get("wav_bytes"), int):
        lines[-1] = (
            f"Recording saved at {result.get('wav_path')} "
            f"({result['wav_bytes']} bytes)."
        )
    if result.get("system_wav_path"):
        sys_line = (
            f"System-audio recording saved at "
            f"{result.get('system_wav_path')}")
        if isinstance(result.get("system_wav_bytes"), int):
            sys_line += f" ({result['system_wav_bytes']} bytes)"
        sys_line += (f" — captured from {result.get('system_device')} "
                     f"({result.get('system_backend')}).")
        lines.append(sys_line)
        if result.get("system_cap_reached"):
            lines.append(
                "The system-audio track hit the 4-hour recording cap — "
                "the system audio after the cap was not recorded."
            )
        if result.get("system_error"):
            lines.append(
                "The system-audio track could not be transcribed: "
                f"{result['system_error']} The system-audio recording "
                "is still saved — run transcribe_audio on it once the "
                "transcription engine is available."
            )
        elif result.get("system_transcript_path"):
            lines.append(
                "System-audio transcript saved at "
                f"{result.get('system_transcript_path')}.")
    if result.get("error"):
        lines.append(
            f"Notes could not be produced: {result['error']} "
            f"The transcript file is at {result.get('transcript_path')} — "
            "run transcribe_audio on the recording once the transcription "
            "engine is available."
        )
        return "\n".join(lines)
    lines.append(f"Transcript saved at {result.get('transcript_path')}.")
    if result.get("live_segment_count"):
        lines.append(
            f"Live transcript held {result['live_segment_count']} "
            "segment(s) during the meeting.")
    # Phase 16 (16d): what translation did, in the stop summary.
    if result.get("translation_target"):
        from . import languages as _languages

        src = _languages.language_by_code(
            result.get("translation_source"))
        dst = _languages.language_by_code(
            result.get("translation_target"))
        lines.append(
            "Translated from %s to %s: %d segment(s) carry a "
            "translation beside the original in the transcript."
            % (src.display if src else result["translation_source"],
               dst.display if dst else result["translation_target"],
               int(result.get("live_translated_segment_count") or 0)))
        if result.get("translation_error"):
            lines.append(
                "Translation stopped part-way: %s — the transcript "
                "keeps the translations that landed; the rest are "
                "originals only." % result["translation_error"])
    notes = result.get("notes") or {}
    summary = str(notes.get("summary") or "")
    if summary:
        lines.append(f"Summary: {summary}")
    else:
        lines.append("No speech was detected in the recording, so there is no summary.")
    items = notes.get("action_items") or []
    if items:
        lines.append("Action items:")
        for item in items:
            lines.append(f"- {item}")
    lines.append(f"Notes saved at {result.get('notes_path')}.")
    lines.append(_NO_DIARISATION_TWO_TRACK
                 if result.get("system_wav_path") else _NO_DIARISATION)
    return "\n".join(lines)


@_funnel_only_fn
def _tool_translate_meeting(action: str = "", source: str = "",
                            target: str = "") -> str:
    """Translate the meeting live, as people talk (Phase 16, 16d).

    start/set-pair pins the source and target languages (from the
    nine VYUK speaks); chunks drop to 15 s and translations appear
    beside the originals, shown not spoken. speak-on speaks the
    translation for the system-audio track only. Only spoken
    sentences go to Gemini (the cloud brain) — the timeline itself
    is never an input. status is a free read; the rest ask first.
    """
    act = (action or "").strip().lower()
    session = get_session()
    if act in ("", "status"):
        return session.translation_status_sentence()
    if act in ("start", "set-pair", "set_pair"):
        _ok, message = session.set_translation(source, target)
        return message
    if act == "stop":
        return session.stop_translation()
    if act == "speak-on":
        return session.set_translation_speaking(True)
    if act == "speak-off":
        return session.set_translation_speaking(False)
    return ("Say 'start' to translate the meeting, 'stop' to stop, "
            "'status' to see the pair, or 'speak-on'/'speak-off' to "
            "hear the translation.")


@_funnel_only_fn
def _tool_meeting_status() -> str:
    status = get_session().status()
    if status["state"] != "recording":
        return "No meeting is recording right now."
    elapsed = status["elapsed_s"]
    elapsed_s = f"{elapsed:.0f} seconds" if isinstance(elapsed, (int, float)) else "unknown"
    line = (
        f"Recording a meeting"
        f"{f' ({status['title']!r})' if status['title'] else ''} — "
        f"started at {status['started_at']}, running for {elapsed_s}. "
        "The recording indicator is on."
    )
    if status["cap_reached"]:
        line += " It has hit the 4-hour recording cap — stop it to save the notes."
    if status.get("system_wav_path"):
        line += (
            f" System audio is also being captured from "
            f"{status.get('system_device')} ({status.get('system_backend')})."
        )
        if status.get("system_cap_reached"):
            line += " The system-audio track has hit the 4-hour cap."
    # Phase 16 (16d): what live translation is doing, if anything.
    if status.get("translation_target"):
        line += (
            f" Translating from {status.get('translation_source')} "
            f"to {status.get('translation_target')} — "
            f"{status.get('live_translated_segment_count') or 0} "
            f"segment(s) translated so far.")
        if status.get("live_translation_error"):
            line += (
                " Translation stopped: "
                f"{status['live_translation_error']}")
    # Build Phase 4: what the live transcript holds so far.
    if status.get("live_engine_error"):
        line += (
            " Live transcription isn't running: "
            f"{status['live_engine_error']} — the recording "
            "continues, and the full transcript is made when "
            "you stop the meeting.")
    elif status.get("live_segment_count"):
        line += (
            f" Live transcript so far: "
            f"{status['live_segment_count']} segment(s), "
            f"{status.get('live_action_item_count') or 0} action "
            "item(s) mentioned.")
    else:
        line += (
            " Nothing has been transcribed yet — the first part "
            "is transcribed after about a minute of talking.")
    return line


@_funnel_only_fn
def _tool_transcribe_audio(filename: str = "") -> str:
    """Transcribe one recording from data/recordings/ via asr.py."""
    if not isinstance(filename, str):
        return "Give the file name of a recording in the recordings folder, e.g. transcribe_audio with filename 'meeting_20261110_120000.wav'."
    name = Path(filename).name
    shown_name = "".join(
        ch if ch.isprintable() else " " for ch in name)[:120]
    if not name:
        return "Give the file name of a recording in the recordings folder, e.g. transcribe_audio with filename 'meeting_20261110_120000.wav'."
    if name != filename:
        return "The file must be a recording in the recordings folder — give just its file name, not a path."
    path = _meeting_dir() / name
    if path.suffix.lower() != ".wav":
        return f"{shown_name} is not a .wav recording — transcribe_audio only takes .wav files from the recordings folder."
    if not path.is_file():
        return f"No recording named {shown_name} is in the recordings folder."
    try:
        transcribed = _transcribe_wav(path)
    except Exception as exc:  # noqa: BLE001 — a bad file is an honest refusal
        return f"Could not transcribe {shown_name}: {exc}"
    if transcribed.get("engine") == "unavailable":
        return (
            f"Transcription is unavailable right now: "
            f"{transcribed.get('error') or 'engine unavailable'}. "
            f"The recording {shown_name} is still saved."
        )
    if transcribed.get("engine") == "no-audio":
        return f"{shown_name} holds no audio, so there is nothing to transcribe."
    text = str(transcribed.get("text") or "").strip()
    partial_note = (str(transcribed.get("error") or "")
                    if transcribed.get("partial") else "")
    if not text:
        if partial_note:
            return (f"No speech could be transcribed from {shown_name}. "
                    f"{partial_note} The recording is still saved.")
        return f"No speech was detected in {shown_name}."
    notes = []
    if partial_note:
        notes.append(partial_note)
    if int(transcribed.get("total_chunks") or 1) > 1:
        notes.append(
            "Transcribed in 2-minute chunks; a word split at a "
            "chunk boundary may be garbled.")
    cap = 20000
    shown = text
    if len(text) > cap:
        shown = text[:cap]
        notes.append(
            f"Showing the first {cap} of {len(text)} characters; "
            "the rest of the transcript was not included here.")
    header = (f"Transcript of {shown_name} (no speaker labels — diarisation "
              "is not available in this build):")
    if notes:
        header += "\n" + "\n".join(notes)
    return f"{header}\n{shown}"


@_funnel_only_fn
def _tool_transcribe_video(video_path: str = "") -> str:
    """Transcribe a video file's audio, by voice (W-80).

    The voice path to a transcript VYUK made itself — the
    input silence-cut and captions were missing. The file is
    named by path (videos live anywhere, not just the
    recordings folder); the transcript is the local
    faster-whisper engine decoding the file's own audio
    stream. Returns JSON with ok / message / segments /
    segments_json / engine / source_path, so the video-edit
    chain can read the segments straight out of the result.
    A missing file, a non-video file, or an unavailable
    engine is an honest refusal, never a fabricated
    transcript. Read-only, local-only. Never raises.
    """
    src = str(video_path or "").strip()
    if not src:
        return json.dumps({
            "ok": False,
            "message": ("Give the video file to transcribe — its "
                        "path, e.g. 'C:\\\\Videos\\\\demo.mp4'."),
            "segments": [], "segments_json": "[]",
            "engine": "unavailable", "source_path": "",
        })
    result = transcribe_video_segments(src)
    if not result.get("ok"):
        return json.dumps({
            "ok": False,
            "message": result.get("error") or "Could not transcribe it.",
            "segments": [], "segments_json": "[]",
            "engine": result.get("engine") or "unavailable",
            "source_path": result.get("source_path") or src,
        })
    segments = result["segments"]
    first = segments[0]["text"][:80] if segments else ""
    return json.dumps({
        "ok": True,
        "message": (f"Transcribed {Path(src).name}: "
                    f"{len(segments)} segments"
                    + (f" — it starts '{first}'." if first else ".")),
        "segments": segments,
        "segments_json": json.dumps(segments),
        "engine": result.get("engine") or "faster-whisper",
        "source_path": result.get("source_path") or src,
    })


@_funnel_only_fn
def _tool_summarise_meeting_recording(filename: str = "") -> str:
    """Summarise one meeting recording (Phase 15, 15.3 — the voice
    path for Proof A: \"what happened in that meeting recording?\").

    Transcript first, summary second, via summarise_meeting_recording
    (the .wav-only, filename-only pipeline): the spoken answer is
    media_summary_speech, generated FROM the summary dict, so the
    main points carry their [mm:ss] stamps and the quote is a
    verbatim segment, never reworded. A missing file, a non-.wav
    file, or an unavailable engine is an honest refusal, never a
    fabricated summary. Extractive only — no cloud polish is wired
    into this tool (the polish leg stays available to callers that
    pass a polish_fn); the speech says so when polish is absent.
    Read-only, local-only. Never raises.
    """
    from .summary import media_summary_speech

    return media_summary_speech(
        summarise_meeting_recording(filename or ""))


def register_all(registry) -> None:
    """Register the six meeting tools (R7-4, meetily pattern)."""
    registry.register(
        name="start_meeting",
        description="Start recording a live meeting from the microphone and save it as a dated .wav file in VYUK's recordings folder. This is the ONLY way a meeting recording starts — it never starts on its own or in the background; the recording indicator shows while it runs. Use when the user asks to record a meeting. System audio (the other side of the call) is captured ONLY when system_audio names a device — the mic only, otherwise.",
        parameters={
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Optional title for the meeting (default: none)"},
                "system_audio": {"type": "string", "description": "Optional system-audio (other side of the call) capture: a device name, or 'default' for the first loopback device. Empty (default) means mic only. The system track is a second recording, transcribed alongside the mic track."},
            },
            "required": [],
        },
        handler=_tool_start_meeting,
    )
    registry.register(
        name="translate_meeting",
        description="Translate a meeting live, as people talk: 'translate this meeting from Japanese to English'. Chunks drop to 15 seconds and the translation appears beside the original, shown not spoken by default. Speak the translation with speak-on — the other side's words only (system audio), never your own mic track. Only spoken sentences go to Gemini (the cloud brain); the timeline itself is never an input. Use when the user asks to translate a meeting or call, what the translation pair is, or to stop / speak the translation.",
        parameters={
            "type": "object",
            "properties": {
                "action": {"type": "string",
                           "description": "One of: 'start' (begin translating), 'stop', 'status' (the pair and how many segments are translated), 'set-pair' (change the languages), 'speak-on' (speak the translation aloud), 'speak-off'"},
                "source": {"type": "string",
                           "description": "For 'start'/'set-pair': the language people are speaking, e.g. 'Japanese'"},
                "target": {"type": "string",
                           "description": "For 'start'/'set-pair': the language to translate into, e.g. 'English'"},
            },
            "required": ["action"],
        },
        handler=_tool_translate_meeting,
    )
    registry.register(
        name="stop_meeting",
        description="Stop the meeting that is recording, transcribe it on this machine with the local speech engine, and write the notes (summary + action items) next to the recording. This is the one action that stops a meeting. Returns where the recording, transcript and notes were saved.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_tool_stop_meeting,
    )
    registry.register(
        name="meeting_status",
        description="Say whether a meeting is recording right now, and for how long it has been running. It only reports — it never starts or stops anything.",
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_tool_meeting_status,
    )
    registry.register(
        name="transcribe_audio",
        description="Transcribe one .wav recording from VYUK's recordings folder into text, using the local speech engine on this machine. The transcript has no speaker labels — diarisation is not available in this build. Use when the user asks for the words in a recording.",
        parameters={
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "File name of the recording in the recordings folder, e.g. 'meeting_20261110_120000.wav'"},
            },
            "required": ["filename"],
        },
        handler=_tool_transcribe_audio,
    )
    registry.register(
        name="transcribe_video",
        description="Transcribe a video file's audio into timestamped segments, using the local speech engine on this machine — the transcript VYUK makes itself from the video. Use when the user asks to transcribe a video, or to cut out the pauses in one (silence-cut and captions build from this transcript). The video is named by its path. A missing file, a non-video file, or an unavailable transcription engine is an honest refusal, never a fabricated transcript.",
        parameters={
            "type": "object",
            "properties": {
                "video_path": {"type": "string", "description": "Path to the video file, e.g. 'C:\\\\Videos\\\\demo.mp4' (required)"},
            },
            "required": ["video_path"],
        },
        handler=_tool_transcribe_video,
    )
    registry.register(
        name="summarise_meeting_recording",
        description="Summarise one meeting recording from VYUK's recordings folder: transcribe it on this machine with the local speech engine, then speak the main points with timestamps and one verbatim quote with its timestamp. The quote is checked against the transcript, never reworded, and there are no speaker labels — diarisation is not available in this build. Use when the user asks what happened in a meeting recording. A missing recording, a non-.wav file, or an unavailable transcription engine is an honest refusal, never a fabricated summary.",
        parameters={
            "type": "object",
            "properties": {
                "filename": {"type": "string", "description": "File name of the recording in the recordings folder, e.g. 'meeting_20261110_120000.wav'"},
            },
            "required": ["filename"],
        },
        handler=_tool_summarise_meeting_recording,
    )
