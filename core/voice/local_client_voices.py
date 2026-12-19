"""Local-live session mixin: TTS engines: Kokoro / Piper / SAPI synthesis and voice resolution.

Batch 5 (skills split, local_client closer): moved verbatim
from core/voice/local_client.py; methods resolve self-calls
through the composed LocalLiveSession class.

B-R1-3s (2026-11-09) — the session TTS path runs Kokoro ONLY
through the isolated child process (core/desktop/kokoro_isolate.py
+ kokoro_child.py): the main process holds NO kokoro-onnx import
here any more. Before this batch _kokoro_synthesize built a
Kokoro ONNX session in-process (from kokoro_onnx import Kokoro)
and _synthesize_kokoro / _speak_kokoro presence-checked it with
a bare `import kokoro_onnx` — so the LIVE voice path ran GPL-3.0
code (phonemizer + espeak-ng, through kokoro-onnx) in-process on
every utterance, even after B-R1-3r isolated the driver wrapper.
The session path is what actually speaks, so this rewire is what
closes the hard block.

LOPHOLE FAMILY — "the live voice path bypassing the isolation":
a presence check that becomes a load; a child failure that falls
to Piper silently (the isolation is bypassed exactly when it
matters); a session-held Kokoro session the boundary cannot see
or reset; a child that outlives the session (a zombie).

ONE design: the session routes ALL Kokoro synthesis through the
SAME boundary (KokoroChild.synthesize) — this module holds NO
kokoro-onnx import (enforced by the AST test in
tests/test_kokoro_isolate.py: after this batch the ONLY
kokoro_onnx importer in the tree is kokoro_child.py); a child
failure is an honest failure (this method returns None) and the
fallback chain records the rung that spoke
(core/voice/local_client_speech.py _speak_via_chain /
_last_tts_rung), never a silent Piper swap; the session's Kokoro
session IS the boundary's child (reset = kill + respawn); the
child dies with the session (close in stop(), plus the stdin-EOF
death watch + atexit backstops in the boundary).

Voice blend (v5.43, M4): the child protocol carries the voice
NAME only — a blended style tensor cannot cross it
(kokoro_child.py validates `voice` as a string, and the protocol
is frozen by B-R1-3r). A configured blend therefore renders the
named base voice through the child, and the dropped blend is
recorded honestly (a [LocalBrain] line, once per session) — the
voice identity is preserved, only the style mix is dropped. The
blend is default-off (_configured_blend returns None when
unconfigured), so this is a cold path.

Rejected alternatives (recorded):
* Leaving the session path in-process with a comment saying
  "isolated" (a comment is not a boundary).
* A session path that silently falls to Piper on a child
  failure (a licence-gated fallback presented as the default).
* A session-held Kokoro session that survives a child kill
  (a poisoned session).
* A child that outlives the session (a zombie).
* Resolving the blend tensor in the main process from the
  voices bin (np.load, data not GPL code) — the tensor still
  cannot cross the frozen child protocol, so the blend would
  be computed and then unusable; the named voice + honest
  record is the faithful shape inside the freeze.
"""

import asyncio
import io
import numpy as np
import sys
import wave
from . import (local_assets)
from ..config import (DATA_DIR, config)
from ..languages import (detect_reply_language, kokoro_voice_for_text,
                         language_by_code)
from .local_client_pcm import (_configured_blend, _kokoro_speed, _loudness_enabled, _normalize_pcm, _normalize_samples, _trim_chunk_pcm, _utterance_loudness_pcm, kokoro_lang_for_voice)
from pathlib import (Path)


# Mac Phase 6, Group A — NSSpeech driver names + per-language voices.
#
# DRIVER NAME (a real gap Phase 2 shipped): pyttsx3 renamed its
# macOS driver from "nsspeech" to "nsss" — the 2.90 wheel already
# ships drivers/nsss.py and NO drivers/nsspeech.py, and VYUK pins
# pyttsx3>=2.90, so pyttsx3.init("nsspeech") raises
# ModuleNotFoundError on every install VYUK allows and the rung
# could never speak (it degraded to text-only, honestly, but
# always). "nsss" is tried first (the current name), "nsspeech"
# second (a hypothetical older install).
NSSPEECH_DRIVER_NAMES = ("nsss", "nsspeech")

# BCP-47 locale identifiers NSSpeech voices carry (pyttsx3's nsss
# driver reports each voice's VoiceLocaleIdentifier, e.g. "hi-IN",
# "zh-CN", "pt-BR"), per Kokoro language code — the code
# detect_reply_language returns for a reply, plus the two
# Englishes for completeness. Preference order inside each tuple:
# the exact locale first, then the bare language. No Mac voice
# inventory is claimed here: which of these a given Mac actually
# has depends on the voices installed on that Mac (System
# Settings > Accessibility > Spoken Content > System Voice),
# and the lookup below reports the absence instead of inventing
# one.
NSSPEECH_LOCALES_BY_KOKORO_CODE: dict[str, tuple[str, ...]] = {
    "en-us": ("en-US", "en"),
    "en-gb": ("en-GB", "en"),
    "hi": ("hi-IN", "hi"),
    "ja": ("ja-JP", "ja"),
    "cmn": ("zh-CN", "zh-TW", "zh"),
    "es": ("es-ES", "es-MX", "es"),
    "fr-fr": ("fr-FR", "fr"),
    "it": ("it-IT", "it"),
    "pt-br": ("pt-BR", "pt"),
}


def _norm_locale(code) -> str:
    return str(code or "").strip().lower().replace("_", "-")


def nsspeech_voice_for_language(lang_code, voices):
    """The NSSpeech voice id for a Kokoro language code, or None.

    Pure selection over pyttsx3 Voice objects (``.id`` + a
    ``.languages`` list of BCP-47 locales, as the nsss driver
    builds them from VoiceLocaleIdentifier). Exact-locale
    matches win in the table's preference order; then any voice
    whose locale shares the requested language ("es" matches
    "es-419" as well as "es-ES"); a voice with no usable locale
    never matches. None means this Mac has no NSSpeech voice
    for the language — the caller declines the rung instead of
    speaking it in the wrong voice.
    """
    wanted = NSSPEECH_LOCALES_BY_KOKORO_CODE.get(
        _norm_locale(lang_code))
    if not wanted:
        return None
    by_locale: dict[str, str] = {}
    bare: dict[str, str] = {}
    for voice in voices or []:
        voice_id = getattr(voice, "id", None)
        if not voice_id:
            continue
        langs = getattr(voice, "languages", None)
        if isinstance(langs, str):
            langs = [langs]
        for locale in langs or []:
            norm = _norm_locale(locale)
            if not norm:
                continue
            by_locale.setdefault(norm, voice_id)
            bare.setdefault(norm.split("-")[0], voice_id)
    for locale in wanted:
        if _norm_locale(locale) in by_locale:
            return by_locale[_norm_locale(locale)]
    for locale in wanted:
        language = _norm_locale(locale).split("-")[0]
        if language in bare:
            return bare[language]
    return None


_SAPI_PRIMARY_LANG_BY_KOKORO_CODE = {
    "en-us": 0x09, "en-gb": 0x09, "hi": 0x39, "ja": 0x11,
    "cmn": 0x04, "es": 0x0A, "fr-fr": 0x0C, "it": 0x10,
    "pt-br": 0x16,
}


def _sapi_voice_primary_langs(voice) -> set:
    langs = getattr(voice, "languages", None)
    if isinstance(langs, (str, int)):
        langs = [langs]
    out = set()
    for entry in langs or []:
        if isinstance(entry, bool):
            continue
        if isinstance(entry, int):
            out.add(entry & 0x3FF)
            continue
        text = str(entry or "").strip()
        if not text:
            continue
        if all(ch in "0123456789abcdefABCDEF" for ch in text) \
                and not any(ch.isalpha() and ch.lower() > "f"
                            for ch in text) and len(text) <= 4 \
                and "-" not in text and "_" not in text:
            try:
                out.add(int(text, 16) & 0x3FF)
                continue
            except ValueError:
                pass
        primary = _norm_locale(text).split("-")[0]
        for code, lang_id in _SAPI_PRIMARY_LANG_BY_KOKORO_CODE.items():
            if primary == _norm_locale(
                    NSSPEECH_LOCALES_BY_KOKORO_CODE[code][0]
            ).split("-")[0]:
                out.add(lang_id)
    return out


def sapi_voice_for_language(lang_code, voices):
    """The SAPI voice id for a Kokoro language code, or None
    when no listed voice carries that language. SAPI reports
    voice languages as LCID values (ints or hex strings) where
    NSSpeech reports BCP-47 locales; both shapes resolve here.
    None means this Windows has no SAPI voice for the
    language: the caller declines instead of speaking Hindi
    text in the default English voice."""
    wanted = _SAPI_PRIMARY_LANG_BY_KOKORO_CODE.get(
        _norm_locale(lang_code))
    if wanted is None:
        return None
    for voice in voices or []:
        voice_id = getattr(voice, "id", None)
        if voice_id and wanted in _sapi_voice_primary_langs(voice):
            return voice_id
    return None


class LocalLiveSessionVoicesMixin:
    async def _synthesize_kokoro(self, text: str,
                                 speed_mult: float = 1.0) -> bytes | None:
        """One chunk of Kokoro PCM, or None when Kokoro can't speak it
        (assets missing / package absent / synthesis failed).
        `speed_mult` is the per-unit pace multiplier (v5.17: 0.92 for
        an emphasized span, 1.0 otherwise) — composed into the Kokoro
        speed inside _kokoro_synthesize."""
        if not local_assets.kokoro_ready():
            return None
        # B-R1-3s: presence is probed through the boundary (a
        # throwaway child interpreter, cached) — this process
        # never imports kokoro_onnx, not even for a check.
        from ..desktop import kokoro_isolate as _isolate

        loop = asyncio.get_running_loop()
        probe = await loop.run_in_executor(
            None, _isolate.probe_engine)
        if not probe["available"]:
            return None
        return await loop.run_in_executor(
            None, self._kokoro_synthesize, text, speed_mult)

    async def _synthesize_piper(self, text: str,
                                speed_mult: float = 1.0) -> bytes | None:
        """One chunk of Piper PCM, or None when Piper can't speak it.
        `speed_mult` is accepted for a uniform synth signature and
        deliberately unused: Piper keeps whole-sentence behaviour
        and emphasis has no pacing effect there (v5.17, M14)."""
        voice_path = Path(DATA_DIR) / "voices" / config.local_tts_voice
        if not voice_path.exists():
            # v5.35: the fallback voice is provisioned like
            # every other asset (the bundled install copy
            # first, then the copy setup downloads into
            # data/voices) — it used to be a file only a
            # manual drop could provide, so this rung of the
            # chain silently never existed on a fresh install.
            try:
                resolved, _cfg = local_assets.piper_paths()
                if resolved.exists():
                    voice_path = resolved
            except Exception:  # noqa: BLE001 — a resolver fault must not mute her
                pass
        if not voice_path.exists():
            return None
        try:
            import piper  # noqa: F401 — presence check, as in _speak_piper
        except ImportError:
            return None
        loop = asyncio.get_running_loop()
        pcm = await loop.run_in_executor(
            None, self._piper_synthesize, text, str(voice_path)
        )
        if pcm and self._backend != "ollama":
            # v5.51 M-3: trim the chunk's ragged silence edges
            # (pad kept) before assembly — see _trim_chunk_pcm.
            pcm = _trim_chunk_pcm(pcm)
            if _loudness_enabled():
                # v5.51 M-2: the per-chunk v5.1 loudness pass is
                # skipped — the post-assembly RMS loudness
                # standard (_utterance_loudness_pcm, applied once
                # per assembled utterance) is now the only gain.
                pass
            else:
                # Mouth craft (v5.1): builtin-chain Piper chunks get the
                # same loudness pass Kokoro gets at synthesis, so a reply
                # that falls back mid-chain doesn't change volume. The
                # Ollama backend's audio stays byte-identical.
                pcm = _normalize_pcm(pcm)
        return pcm

    async def _speak_kokoro(self, text: str) -> bool:
        """Kokoro via the isolated child process — the built-in
        backend's first voice. Only attempted when the
        auto-downloaded assets are on disk."""
        if not local_assets.kokoro_ready():
            return False
        # B-R1-3s: presence is probed through the boundary (a
        # throwaway child interpreter, cached) — this process
        # never imports kokoro_onnx, not even for a check.
        from ..desktop import kokoro_isolate as _isolate

        if not _isolate.probe_engine()["available"]:
            return False

        from .local_client_chunking import _split_sentences

        sentences = _split_sentences(text)
        loop = asyncio.get_running_loop()
        if len(sentences) <= 1:
            pcm = await loop.run_in_executor(
                None, self._kokoro_synthesize, text)
            if not pcm:
                return False
            pcm = _utterance_loudness_pcm([pcm])[0]
            return await self._play_pcm(pcm) is not False
        queue: asyncio.Queue = asyncio.Queue(maxsize=2)
        done = object()

        async def _produce():
            try:
                for sentence in sentences:
                    if not getattr(self, "_speaking", True):
                        break
                    if not getattr(self, "_running", True):
                        break
                    pcm = await loop.run_in_executor(
                        None, self._kokoro_synthesize, sentence)
                    await queue.put(pcm)
                    if not pcm:
                        break
            except asyncio.CancelledError:
                raise
            except Exception:
                await queue.put(None)
                return
            await queue.put(done)

        producer = asyncio.create_task(_produce())
        played = False
        failed = False
        try:
            while True:
                pcm = await queue.get()
                if pcm is done:
                    break
                if not pcm:
                    failed = True
                    break
                if not getattr(self, "_speaking", True):
                    break
                if not getattr(self, "_running", True):
                    break
                pcm = _utterance_loudness_pcm([pcm])[0]
                if await self._play_pcm(pcm) is not False:
                    played = True
                else:
                    failed = True
        finally:
            producer.cancel()
            try:
                await producer
            except asyncio.CancelledError:
                pass
        if played and failed:
            self._last_tts_partial = True
            print("[LocalBrain] Kokoro sentence stream stopped "
                  "partway; the rest was not spoken.")
        return played

    # -- the isolated Kokoro child (B-R1-3s) -------------------------
    def _kokoro_child_for_session(self, _isolate):
        """The session's persistent KokoroChild, created lazily.
        Returns None when it cannot be created (never raises) —
        the caller then reports Kokoro as unavailable, exactly
        as a missing engine. Created here, in the executor
        thread that synthesizes; KokoroChild() itself is cheap
        (the child spawns lazily inside synthesize())."""
        child = getattr(self, "_kokoro_child", None)
        if child is not None:
            return child
        try:
            child = _isolate.KokoroChild()
        except Exception as e:  # noqa: BLE001 — the reason IS the report
            print(f"[LocalBrain] Kokoro child could not be created: {e}")
            return None
        self._kokoro_child = child
        return child

    def _close_kokoro_child(self) -> None:
        """Kill the session's Kokoro child, if any (session
        teardown — called from stop()). Best-effort, never
        raises. A synthesize in flight on the executor thread
        sees the dead child as an honest failure, never a crash:
        the boundary kills the child on any failure and the
        next call would respawn — but after stop() there is no
        next call, the session is over."""
        child = getattr(self, "_kokoro_child", None)
        self._kokoro_child = None
        if child is None:
            return
        try:
            child.close()
        except Exception:  # noqa: BLE001 — teardown must not raise
            pass

    def _kokoro_synthesize(self, text: str,
                           speed_mult: float = 1.0) -> bytes | None:
        """Blocking Kokoro synthesis → 24 kHz int16 PCM (executor only).
        B-R1-3s: the engine runs ONLY in the isolated child
        process (core/desktop/kokoro_isolate.py + kokoro_child.py)
        — this method holds NO kokoro-onnx import and builds NO
        in-process ONNX session. One JSON request in (text, voice,
        lang, speed, paths), one float32 render out; a child
        failure is an honest None (the caller falls through to
        the next rung, which records the rung that spoke — never
        a silent Piper swap).
        Kokoro emits float32 samples at 24 kHz natively — exactly our
        playback rate — so conversion is a scale-and-clip. The pace
        composes (v5.17): config.kokoro_speed (clamped at read time —
        see _kokoro_speed) × the session multiplier (the speech
        override, else config.briefing_speed — see
        _session_speed_mult) × `speed_mult`, the per-unit emphasis
        multiplier (0.92 for an emphasized span, else 1.0). The
        composed speed is capped at 4.0 — the child protocol's
        own ceiling (its _validate refuses anything above it);
        the composed product is positive by construction (every
        factor is positive), so only the top needs the cap.
        The float samples are loudness-normalized before conversion (v5.1), so
        Kokoro is the one place both the chunked stream and the
        whole-text path get the same level.
        Automatic voice switching (v5.41, Kokoro path only): with
        config.voice_auto_switch on, the utterance's voice follows
        the reply's detected language (core.languages) and the
        synthesis language follows that voice; English, short or
        ambiguous text keeps the configured home voice. With the
        toggle off this is exactly the pre-v5.41 behaviour. The
        Piper and SAPI rungs never switch.
        Voice blend (v5.43, M4): a configured blend CANNOT cross
        the child protocol — the child validates `voice` as a
        string name, and the protocol is frozen (B-R1-3r). A
        configured blend therefore renders the named base voice
        through the child, and the dropped blend is recorded
        honestly (once per session, below) — the voice identity
        is preserved, only the style mix is dropped. The blend
        is default-off, so this is a cold path."""
        if not isinstance(text, str) or not text.strip():
            return None
        try:
            from ..desktop import kokoro_isolate as _isolate

            child = self._kokoro_child_for_session(_isolate)
            if child is None:
                return None

            voice = config.kokoro_voice
            if getattr(config, "voice_auto_switch", False):
                voice = kokoro_voice_for_text(text, voice)
            blend = _configured_blend()
            if blend is not None and not getattr(
                    self, "_kokoro_blend_warned", False):
                self._kokoro_blend_warned = True
                print(f"[LocalBrain] Kokoro voice blend {blend[0]!r} "
                      f"({blend[1]:.2f}) cannot cross the isolated "
                      "child protocol (voice is a name there, not a "
                      "tensor) — the named voice speaks instead "
                      f"({voice!r}).")
            model_path, voices_path = local_assets.kokoro_paths()
            out = child.synthesize({
                "text": text, "voice": voice,
                "speed": min(4.0, _kokoro_speed()
                             * self._session_speed_mult() * speed_mult),
                "lang": kokoro_lang_for_voice(voice),
                "model_path": str(model_path),
                "voices_path": str(voices_path),
            })
            if not out["ok"]:
                print(f"[LocalBrain] Kokoro synthesis failed: "
                      f"{out['reason']}")
                return None
            samples = np.asarray(out["samples"], dtype=np.float32).ravel()
            rate = int(out["rate"])
            if rate != config.sample_rate_out and samples.size:
                target = int(samples.size * config.sample_rate_out / rate)
                samples = np.interp(
                    np.linspace(0, samples.size, target, endpoint=False),
                    np.arange(samples.size),
                    samples,
                )
            if _loudness_enabled():
                # v5.51 M-2: the per-chunk v5.1 loudness pass is
                # skipped — the post-assembly RMS loudness
                # standard (_utterance_loudness_pcm, applied once
                # per assembled utterance) is now the only gain.
                pass
            else:
                samples = _normalize_samples(samples)
            pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype(np.int16)
            # v5.51 M-3: trim the chunk's ragged silence edges
            # (pad kept) before assembly — see _trim_chunk_pcm.
            # (This method serves only the builtin chain — the
            # Ollama backend has no Kokoro rung — so no backend
            # gate is needed here.)
            return _trim_chunk_pcm(pcm.tobytes())
        except Exception as e:  # noqa: BLE001
            print(f"[LocalBrain] Kokoro synthesis failed: {e}")
            return None

    async def _speak_piper(self, text: str) -> bool:
        voice_path = Path(DATA_DIR) / "voices" / config.local_tts_voice
        if not voice_path.exists():
            return False
        try:
            import piper  # noqa: F401 — presence check; real load is in _piper_synthesize
        except ImportError:
            return False

        loop = asyncio.get_running_loop()
        pcm = await loop.run_in_executor(
            None, self._piper_synthesize, text, str(voice_path)
        )
        if not pcm:
            return False
        if self._backend != "ollama":
            # v5.51 M-3: trim the utterance's ragged silence edges
            # (pad kept) — see _trim_chunk_pcm.
            pcm = _trim_chunk_pcm(pcm)
            if _loudness_enabled():
                # v5.51 M-2: the whole-text utterance is already
                # assembled (one synthesis), so the RMS loudness
                # standard applies here, once — the choke point
                # for non-chunked Piper.
                pcm = _utterance_loudness_pcm([pcm])[0]
            else:
                pcm = _normalize_pcm(pcm)  # v5.1 loudness — see _synthesize_piper
        return await self._play_pcm(
            pcm, text_len=len(text)) is not False

    def _piper_synthesize(self, text: str, voice_path: str) -> bytes | None:
        """Blocking Piper synthesis → 24 kHz int16 PCM (executor only)."""
        try:
            from piper import PiperVoice

            if self._piper_voice is None or self._piper_voice_path != voice_path:
                self._piper_voice = PiperVoice.load(voice_path)
                self._piper_voice_path = voice_path

            buf = io.BytesIO()
            with wave.open(buf, "wb") as wav_out:
                self._piper_voice.synthesize(text, wav_out)
            buf.seek(0)
            with wave.open(buf, "rb") as wav_in:
                rate = wav_in.getframerate()
                frames = wav_in.readframes(wav_in.getnframes())

            samples = np.frombuffer(frames, dtype=np.int16).astype(np.float32)
            if rate != config.sample_rate_out and samples.size:
                target = int(samples.size * config.sample_rate_out / rate)
                samples = np.interp(
                    np.linspace(0, samples.size, target, endpoint=False),
                    np.arange(samples.size),
                    samples,
                )
            return samples.astype(np.int16).tobytes()
        except Exception as e:  # noqa: BLE001
            print(f"[LocalBrain] Piper synthesis failed: {e}")
            return None

    async def _speak_sapi(self, text: str) -> bool:
        if sys.platform != "win32":
            return False
        try:
            import pyttsx3
        except ImportError:
            return False
        loop = asyncio.get_running_loop()
        try:
            spoke = await loop.run_in_executor(
                None, self._sapi_speak, text)
        except Exception:
            return False
        return spoke is True

    def _sapi_speak(self, text: str) -> bool:
        """Speak one text through SAPI; True when it spoke.
        The voice follows the reply's detected language, the
        mirror of _nsspeech_speak: a matching SAPI voice is
        set before speaking, and a proven absence declines
        (False, text-only with the rung named by the caller)
        instead of speaking the reply in the wrong voice. A
        broken voice query falls back to the default voice;
        only a proven absence declines."""
        import pyttsx3

        engine = pyttsx3.init()
        self._system_tts_engine = engine
        try:
            lang = detect_reply_language(text)
            if lang is not None:
                try:
                    voices = engine.getProperty("voices") or []
                except Exception:
                    voices = None
                if voices is not None:
                    voice_id = sapi_voice_for_language(lang, voices)
                    if voice_id is None:
                        display = language_by_code(lang)
                        name = display.display if display else lang
                        print(f"[LocalBrain] SAPI has no voice "
                              f"for {name} — running text-only "
                              "for this reply.")
                        return False
                    engine.setProperty("voice", voice_id)
            engine.say(text)
            engine.runAndWait()
            return True
        finally:
            if getattr(self, "_system_tts_engine", None) is engine:
                self._system_tts_engine = None
            engine.stop()

    # Mac Phase 2 (D-MAC-7/8) + Phase 6 Group A: the macOS rung of
    # the same chain — NSSpeech through pyttsx3, the mirror of
    # _speak_sapi. pyttsx3 is already a hard dependency and its
    # darwin driver IS NSSpeech; the explicit driver name keeps a
    # misconfigured install from silently speaking through
    # another driver, and the darwin gate keeps this rung off
    # Windows (where SAPI owns it) and off Linux (where there is
    # no system voice). SAPI missing on Mac is expected, never an
    # error — this rung is what is reported instead. Phase 6:
    # the rung speaks the reply's language (a voice is selected
    # per language — see _nsspeech_speak) and DECLINES when this
    # Mac has no voice for that language, so the chain falls
    # through to text-only with the rung named — never a wrong-
    # voice claim, never a crash.
    async def _speak_nsspeech(self, text: str) -> bool:
        if sys.platform != "darwin":
            return False
        try:
            import pyttsx3  # noqa: F401 — presence check
        except ImportError:
            return False
        loop = asyncio.get_running_loop()
        try:
            spoke = await loop.run_in_executor(
                None, self._nsspeech_speak, text)
        except Exception:  # noqa: BLE001 — a failed NSSpeech
            # engine is a missing rung, never a broken reply
            return False
        return spoke is True

    def _nsspeech_speak(self, text: str) -> bool:
        """Speak one text through NSSpeech; True when it spoke.

        The driver is tried as "nsss" then "nsspeech" (pyttsx3
        renamed its macOS driver; see NSSPEECH_DRIVER_NAMES).
        The voice follows the reply's detected language
        (``detect_reply_language`` — the same detector the
        Kokoro path uses): a matching NSSpeech voice is set
        before speaking, and when this Mac has NO voice for
        that language the rung declines (False — the chain
        falls through to text-only with NSSpeech named) instead
        of speaking Hindi in an English voice. An undetected
        language (English, short or ambiguous text) speaks with
        the engine's default voice, and a voice query that
        itself fails also falls back to the default voice — a
        broken query must not mute the rung; only a PROVEN
        absence declines. Any engine failure raises, and the
        caller turns it into a missing rung."""
        import pyttsx3

        engine = None
        last_error = None
        for driver in NSSPEECH_DRIVER_NAMES:
            try:
                engine = pyttsx3.init(driver)
                break
            except Exception as e:  # noqa: BLE001 — try the next name
                last_error = e
        if engine is None:
            raise RuntimeError(
                "NSSpeech engine unavailable "
                f"({NSSPEECH_DRIVER_NAMES[0]!r} / "
                f"{NSSPEECH_DRIVER_NAMES[1]!r} both failed: "
                f"{last_error})")
        try:
            lang = detect_reply_language(text)
            if lang is not None:
                try:
                    voices = engine.getProperty("voices") or []
                except Exception:  # noqa: BLE001 — a broken voice
                    # query must not mute the rung; the engine's
                    # default voice speaks instead (below)
                    voices = None
                if voices is not None:
                    voice_id = nsspeech_voice_for_language(lang, voices)
                    if voice_id is None:
                        display = language_by_code(lang)
                        name = display.display if display else lang
                        print(f"[LocalBrain] NSSpeech has no voice "
                              f"for {name} — running text-only for "
                              "this reply.")
                        return False
                    engine.setProperty("voice", voice_id)
            engine.say(text)
            engine.runAndWait()
            return True
        finally:
            if getattr(self, "_system_tts_engine", None) is engine:
                self._system_tts_engine = None
            engine.stop()

    @property
    def voice_ready(self) -> bool:
        """Phase 1 (C05): the STT/voice-readiness signal, distinct
        from is_connected.

        True only when the faster-whisper ears are actually
        loaded in this session (self._whisper set by
        _ensure_whisper). Before this, _prepare_builtin awaited
        _ensure_whisper and discarded the result, so a session
        with dead ears degraded to typed input with no signal
        anywhere saying voice was down. Note the difference from
        local_assets.voice_ready(): that reports whether the
        whisper weights are PRESENT on disk; this reports
        whether they are LOADED in this session. A session can
        be fully connected (is_connected True) while this is
        False — that split is exactly what C05 is about."""
        return self._whisper is not None

