"""Installer Phase 3, slice B — degradation wording, quota sentence,
capability matrix, offline first run.

Covers core/degradation.py (banner conditioned on sign-in +
connectivity; the per-reply voice-downloading note; the wake-word
arriving message), core/voice/lite_client_session.py (the lite
abilities line grounded per connectivity; the per-reply note on
lite replies), core/voice/local_client_lifecycle.py (the
full-session per-reply note via the _speak wrapper),
core/brain/engine_health.py (can_serve's OAuth sign-in — already
correct in code, pinned here), and the wizard mic-page wake row
(gui/onboarding_pages.py _refresh_download_status only).

Matrix grounding recorded here (verified in code during this
slice — see the phase log for file:line evidence):

- (a) calendar/mail offline queueing: NOT wired. The outbox
  exists (core/resilience/resilience_outbox.py) and the wiring
  class exposes deliver_outbox/enqueue_outbox, but no production
  caller enqueues a calendar/mail payload — and no user-facing
  copy promises queueing, so there is nothing to remove; the
  matrix cell stays "no offline queueing", now verified rather
  than unverified.
- (b) offline weather/day/mail claims: fixed — the lite
  abilities line is built per connectivity/sign-in (see
  LiteAbilitiesTests), and the tools themselves need the network
  (get_weather is Open-Meteo over HTTPS; day/mail are Google).
- (c) VLM cells: grounded — VLM provisioning runs only on the
  Quality tier or an explicit pick (vlm_tier_allowed), its
  failures never fail the pack, and OCR is the stated cover;
  no user-facing copy promises VLM vision on Lite/Balanced.
- (d) Ollama cells: grounded — can_serve checks only that the
  host is configured (reachability is a connect-time check,
  stated in the answer), and _check_ollama refuses honestly
  offline ("Local brain offline — is Ollama running?").

Harness mirrors tests/test_install_phase2_wizard_shell.py: the
sounddevice stub (the lab has no PortAudio), the
voice_assistant.* alias, and a data/ guard that snapshots only
files up to 64 MB (a test run once OOM-killed the cell reading
a multi-GB GGUF .part — large files are skipped, never deleted
or restored). Qt tests need PySide6; without it they skip,
following the programme's standing optional-dependency skips.
"""

import asyncio
import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import types as _types_mod
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Lab has no PortAudio: stub sounddevice.
try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    _fake_sd = _types_mod.ModuleType("sounddevice")
    sys.modules["sounddevice"] = _fake_sd

from core import degradation  # noqa: E402
from core.brain import engine_health as eh  # noqa: E402
from core.brain import brain_session_core as bsc  # noqa: E402
from core.provider_identity import Engine  # noqa: E402
from core.voice import lite_client_session as lite_mod  # noqa: E402
from core.voice import local_assets as assets_mod  # noqa: E402
from core.voice import local_assets_ensure as ensure_mod  # noqa: E402
from core.voice import local_client_lifecycle as lifecycle_mod  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication as _QA  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QA = None
    _QT = False

_APP = None
_VA_SNAPSHOT = None
PagesMixin = None
_facade = None


def setUpModule():
    """The voice_assistant.* alias, then the GUI import (the
    onboarding wake-row tests need PagesMixin unbound — no dialog
    is ever constructed here)."""
    global _APP, _VA_SNAPSHOT, _QT, PagesMixin, _facade
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    if not _QT:
        return
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    try:
        from gui.onboarding_pages import (  # noqa: E402
            PagesMixin as _PM)
        import voice_assistant.core.gui_facade as _fac  # noqa: E402
        PagesMixin = _PM
        _facade = _fac
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        _QT = False


def tearDownModule():
    global _VA_SNAPSHOT
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    if _VA_SNAPSHOT is not None:
        sys.modules.update(_VA_SNAPSHOT)
    _VA_SNAPSHOT = None


class _DataGuard:
    """Restore data/ after a test. Only snapshot files up to
    64 MB (the Phase 2 OOM lesson: a multi-GB GGUF .part in
    data/ must never be read into RAM); larger files are out of
    scope — tests must not modify them, and the guard never
    deletes or restores them."""

    _MAX_SNAPSHOT_BYTES = 64 * 1024 * 1024

    def _scan(self):
        found = {}
        for path in sorted((ROOT / "data").rglob("*")):
            if not path.is_file():
                continue
            try:
                if path.stat().st_size > self._MAX_SNAPSHOT_BYTES:
                    continue
                found[str(path)] = path.read_bytes()
            except Exception:  # noqa: BLE001 — unreadable: skip
                pass
        return found

    def __enter__(self):
        self._before = self._scan()
        return self

    def __exit__(self, *exc):
        after = self._scan()
        for path, content in self._before.items():
            try:
                if after.get(path) != content:
                    pathlib.Path(path).write_bytes(content)
            except Exception:  # noqa: BLE001 — restore is best-effort
                pass
        for path in after:
            if path not in self._before:
                try:
                    pathlib.Path(path).unlink()
                except Exception:  # noqa: BLE001 — best-effort
                    pass
        return False


class _GuardedCase(unittest.TestCase):
    """Base for tests that can touch data/ (session runs write
    memory; the ensure tests write download state)."""

    def setUp(self):
        super().setUp()
        self._guard = _DataGuard()
        self._guard.__enter__()
        self.addCleanup(self._guard.__exit__)


def _pack(voice_state="waiting", run_state="idle", voice_ready=False,
          voice_done=0, voice_total=None, voice_error=None,
          ears_state="waiting", brain_state="waiting"):
    """A canned pack_progress() dict."""
    return {
        "state": run_state,
        "complete": False,
        "current_stage": "voice",
        "stages": [
            {"stage": "ears", "state": ears_state, "done_bytes": 0,
             "total_bytes": None, "ready": False, "error": None},
            {"stage": "voice", "state": voice_state,
             "done_bytes": voice_done, "total_bytes": voice_total,
             "ready": voice_ready, "error": voice_error},
            {"stage": "brain", "state": brain_state, "done_bytes": 0,
             "total_bytes": None, "ready": False, "error": None},
        ],
        "ready": {"ears": False, "voice": voice_ready, "brain": False},
    }


class BannerConditioningTests(unittest.TestCase):
    """degradation_notice() across signed-in x online."""

    def _notice(self, signed_in, online, ears=False, voice=False):
        with mock.patch.object(degradation, "whisper_ready",
                               return_value=ears), \
             mock.patch.object(degradation, "kokoro_voice_ready",
                               return_value=voice), \
             mock.patch.object(degradation, "wake_word_note",
                               return_value=""):
            return degradation.degradation_notice(
                signed_in=signed_in, online=online)

    def test_signed_in_online_keeps_the_old_sentence(self):
        notice = self._notice(True, True)
        self.assertIsNotNone(notice)
        self.assertIn("She can still hear you through the cloud",
                      notice["text"])
        self.assertIn("her voice is not ready", notice["text"])
        self.assertEqual(notice["fix_route"], "Settings → Voice")

    def test_signed_in_offline_names_the_missing_connection(self):
        notice = self._notice(True, False)
        self.assertNotIn("She can still hear you through the cloud",
                         notice["text"])
        self.assertIn("can't be reached right now", notice["text"])
        self.assertIn("type your message instead", notice["text"])

    def test_not_signed_in_online_names_the_sign_in(self):
        notice = self._notice(False, True)
        self.assertNotIn("She can still hear you through the cloud",
                         notice["text"])
        self.assertIn("until you sign in with Google",
                      notice["text"])
        self.assertIn("Settings → Brain", notice["text"])

    def test_not_signed_in_offline_names_both(self):
        notice = self._notice(False, False)
        self.assertNotIn("She can still hear you through the cloud",
                         notice["text"])
        self.assertIn("you're not signed in", notice["text"])
        self.assertIn("no connection", notice["text"])

    def test_ears_missing_is_named_and_cloud_still_conditioned(self):
        notice = self._notice(True, True, ears=False, voice=True)
        self.assertIn("her ears (speech recognition) are not ready",
                      notice["text"])
        self.assertNotIn("her voice is not ready", notice["text"])

    def test_nothing_degraded_is_no_banner(self):
        notice = self._notice(True, True, ears=True, voice=True)
        self.assertIsNone(notice)

    def test_wake_note_rides_the_banner_when_arriving(self):
        with mock.patch.object(degradation, "whisper_ready",
                               return_value=False), \
             mock.patch.object(degradation, "kokoro_voice_ready",
                               return_value=False), \
             mock.patch.object(
                 degradation, "wake_word_note",
                 return_value="The wake word ('Hey VYUK') is still "
                              "downloading — press the mic button to "
                              "talk for now."):
            notice = degradation.degradation_notice(
                signed_in=True, online=True)
        self.assertIn("wake word", notice["text"])
        self.assertIn("mic button", notice["text"])

    def test_live_detection_reads_sign_in_before_probing(self):
        # Not signed in: no probe is needed (the claim is false
        # either way), so cloud_reachable must not even run.
        with mock.patch.object(degradation, "whisper_ready",
                               return_value=False), \
             mock.patch.object(degradation, "kokoro_voice_ready",
                               return_value=False), \
             mock.patch.object(degradation, "wake_word_note",
                               return_value=""), \
             mock.patch.object(degradation, "cloud_signed_in",
                               return_value=False), \
             mock.patch.object(degradation, "cloud_reachable",
                               side_effect=AssertionError("probed")):
            notice = degradation.degradation_notice()
        self.assertIn("until you sign in with Google", notice["text"])


class CloudProbeTests(unittest.TestCase):
    """The cached cloud-host probe."""

    def setUp(self):
        degradation._CLOUD_PROBE_CACHE["at"] = 0.0
        degradation._CLOUD_PROBE_CACHE["value"] = False

    def tearDown(self):
        degradation._CLOUD_PROBE_CACHE["at"] = 0.0
        degradation._CLOUD_PROBE_CACHE["value"] = False

    def _listener(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        sock.listen(1)
        return sock

    def test_probe_answers_on_a_listening_host(self):
        listener = self._listener()
        try:
            host, port = listener.getsockname()
            with mock.patch.object(degradation, "_CLOUD_PROBE_HOST",
                                   host), \
                 mock.patch.object(degradation, "_CLOUD_PROBE_PORT",
                                   port):
                self.assertTrue(degradation._probe_cloud_reachable())
        finally:
            listener.close()

    def test_probe_fails_on_a_closed_port(self):
        listener = self._listener()
        host, port = listener.getsockname()
        listener.close()
        with mock.patch.object(degradation, "_CLOUD_PROBE_HOST",
                               host), \
             mock.patch.object(degradation, "_CLOUD_PROBE_PORT",
                               port):
            self.assertFalse(degradation._probe_cloud_reachable())

    def test_reachable_caches_for_sixty_seconds(self):
        calls = []
        with mock.patch.object(
                degradation, "_probe_cloud_reachable",
                side_effect=lambda: calls.append(1) or True):
            self.assertTrue(degradation.cloud_reachable())
            self.assertTrue(degradation.cloud_reachable())
        self.assertEqual(len(calls), 1)

    def test_reachable_reprobes_after_expiry(self):
        calls = []
        with mock.patch.object(
                degradation, "_probe_cloud_reachable",
                side_effect=lambda: calls.append(1) or False):
            self.assertFalse(degradation.cloud_reachable())
            degradation._CLOUD_PROBE_CACHE["at"] -= 61.0
            self.assertFalse(degradation.cloud_reachable())
        self.assertEqual(len(calls), 2)

class LiteAbilitiesTests(unittest.TestCase):
    """The lite abilities line, grounded per connectivity."""

    def test_online_signed_in_claims_everything(self):
        line = lite_mod._lite_abilities_line(
            online=True, signed_in=True)
        self.assertIn("weather", line)
        self.assertIn("your day", line)
        self.assertIn("your mail", line)
        self.assertIn("the time", line)
        self.assertIn("open apps", line)

    def test_online_not_signed_in_drops_day_and_mail(self):
        line = lite_mod._lite_abilities_line(
            online=True, signed_in=False)
        self.assertIn("weather", line)
        self.assertNotIn("your day", line)
        self.assertNotIn("your mail", line)

    def test_offline_drops_weather_day_and_mail(self):
        for signed_in in (True, False):
            line = lite_mod._lite_abilities_line(
                online=False, signed_in=signed_in)
            self.assertNotIn("weather", line)
            self.assertNotIn("your day", line)
            self.assertNotIn("your mail", line)
            self.assertIn("the time", line)
            self.assertIn("your system", line)
            self.assertIn("open apps", line)

    def test_live_resolution_reads_the_degradation_facts(self):
        with mock.patch.object(degradation, "cloud_reachable",
                               return_value=False), \
             mock.patch.object(degradation, "cloud_signed_in",
                               return_value=True):
            line = lite_mod._lite_abilities_line()
        self.assertNotIn("weather", line)
        self.assertNotIn("your mail", line)

    def test_unreadable_facts_claim_least(self):
        with mock.patch.object(degradation, "cloud_reachable",
                               side_effect=RuntimeError("boom")), \
             mock.patch.object(degradation, "cloud_signed_in",
                               side_effect=RuntimeError("boom")):
            line = lite_mod._lite_abilities_line()
        self.assertNotIn("weather", line)
        self.assertNotIn("your mail", line)
        self.assertIn("the time", line)


class VoiceNoteTests(unittest.TestCase):
    """degradation.voice_downloading_note() (F2's wording)."""

    def _note(self, progress):
        with mock.patch.object(degradation, "pack_progress",
                               return_value=progress):
            return degradation.voice_downloading_note()

    def test_downloading_names_real_byte_counts(self):
        note = self._note(_pack(
            voice_state="downloading", run_state="downloading",
            voice_done=100_000_000, voice_total=337_000_000))
        self.assertIn("Voice is still downloading", note)
        self.assertIn("100 MB of 337 MB", note)
        self.assertIn("answers in text", note)

    def test_partial_counts_as_downloading(self):
        note = self._note(_pack(
            voice_state="partial", run_state="idle",
            voice_done=28_000_000))
        self.assertIn("Voice is still downloading", note)
        self.assertIn("28 MB in so far", note)

    def test_waiting_behind_a_running_pack_is_the_plain_note(self):
        note = self._note(_pack(
            voice_state="waiting", run_state="downloading"))
        self.assertEqual(
            "Voice is still downloading — VYUK answers in text "
            "until it lands.", note)

    def test_paused_says_paused_with_the_resume_pointer(self):
        note = self._note(_pack(
            voice_state="paused", run_state="paused",
            voice_done=10_000_000))
        self.assertIn("paused", note)
        self.assertIn("Resume it", note)

    def test_failed_says_did_not_finish_never_still_downloading(self):
        note = self._note(_pack(
            voice_state="waiting", run_state="failed",
            voice_error="connection reset"))
        self.assertIn("didn't finish", note)
        self.assertNotIn("still downloading", note)

    def test_voice_ready_is_no_note(self):
        note = self._note(_pack(
            voice_state="done", run_state="complete", voice_ready=True))
        self.assertEqual("", note)

    def test_waiting_with_no_run_is_no_note(self):
        note = self._note(_pack(
            voice_state="waiting", run_state="idle"))
        self.assertEqual("", note)

    def test_marker_check_spots_an_existing_note(self):
        self.assertTrue(degradation.text_has_downloading_note(
            "I'm still setting up — my voice is downloading."))
        self.assertTrue(degradation.text_has_downloading_note(
            "Voice is still downloading — answers in text."))
        self.assertFalse(degradation.text_has_downloading_note(
            "It's three o'clock."))

class WakeNoteTests(unittest.TestCase):
    """degradation.wake_word_note() (F3's message)."""

    def _note(self, wake_ready, progress):
        with mock.patch.object(degradation, "wake_model_ready",
                               return_value=wake_ready), \
             mock.patch.object(degradation, "pack_progress",
                               return_value=progress):
            return degradation.wake_word_note()

    def test_wake_ready_is_no_message(self):
        note = self._note(True, _pack(run_state="complete"))
        self.assertEqual("", note)

    def test_downloading_says_arriving_and_names_the_mic_button(self):
        note = self._note(False, _pack(
            voice_state="downloading", run_state="downloading"))
        self.assertIn("wake word ('Hey VYUK') is still downloading",
                      note)
        self.assertIn("press the mic button", note)

    def test_queued_behind_the_ears_still_counts_as_arriving(self):
        note = self._note(False, _pack(
            voice_state="waiting", run_state="downloading",
            ears_state="downloading"))
        self.assertIn("still downloading", note)
        self.assertIn("mic button", note)

    def test_paused_says_paused(self):
        note = self._note(False, _pack(
            voice_state="paused", run_state="paused"))
        self.assertIn("paused with the download", note)
        self.assertIn("mic button", note)

    def test_failed_says_did_not_download_never_arriving(self):
        note = self._note(False, _pack(
            voice_state="waiting", run_state="failed",
            voice_error="connection reset"))
        self.assertIn("didn't download", note)
        self.assertNotIn("still downloading", note)
        self.assertIn("mic button", note)

    def test_idle_pack_promises_no_arrival(self):
        note = self._note(False, _pack(
            voice_state="waiting", run_state="idle"))
        self.assertEqual("", note)


class _FakeSpeech:
    """Stand-in for the speech mixin's _speak: records the rung
    that (supposedly) spoke."""

    async def _speak(self, text):
        self._last_tts_rung = getattr(self, "_fake_rung", None)


class _Talker(lifecycle_mod.LocalLiveSessionLifecycleMixin, _FakeSpeech):
    """The lifecycle mixin alone + a fake speech chain, so the
    F2 _speak wrapper is exercised without a real session."""

    def _default_confirm_lite_plan(self, text):
        # The real one lives on the plan/goal mixin, which this
        # minimal subclass does not include; the wrapper under
        # test never consults it.
        return False


class FullSessionNoteTests(unittest.IsolatedAsyncioTestCase):
    """The _speak wrapper on LocalLiveSessionLifecycleMixin."""

    def _talker(self, rung):
        talker = _Talker()
        talker._fake_rung = rung
        heard = []
        talker.on_transcript = (
            lambda role, text: heard.append((role, text)))
        return talker, heard

    async def test_text_only_reply_gets_the_note(self):
        talker, heard = self._talker(None)
        note = ("Voice is still downloading — VYUK answers in text "
                "until it lands.")
        with mock.patch.object(degradation, "voice_downloading_note",
                               return_value=note):
            await talker._speak("It's three o'clock.")
        self.assertEqual([("assistant", note)], heard)

    async def test_spoken_reply_gets_no_note(self):
        talker, heard = self._talker("kokoro")
        with mock.patch.object(degradation, "voice_downloading_note",
                               return_value="Voice is still downloading."):
            await talker._speak("It's three o'clock.")
        self.assertEqual([], heard)

    async def test_no_note_when_nothing_is_downloading(self):
        talker, heard = self._talker(None)
        with mock.patch.object(degradation, "voice_downloading_note",
                               return_value=""):
            await talker._speak("It's three o'clock.")
        self.assertEqual([], heard)

    async def test_reply_already_carrying_a_note_gets_no_second(self):
        talker, heard = self._talker(None)
        with mock.patch.object(degradation, "voice_downloading_note",
                               return_value="Voice is still downloading."):
            await talker._speak(
                "I'm still setting up — my voice is downloading.")
        self.assertEqual([], heard)

    async def test_no_transcript_callback_is_not_a_crash(self):
        talker, _heard = self._talker(None)
        talker.on_transcript = None
        with mock.patch.object(degradation, "voice_downloading_note",
                               return_value="Voice is still downloading."):
            await talker._speak("It's three o'clock.")
        # The lite/Groq speech helpers run this wrapper with no
        # on_transcript — the note simply does not emit there.


class _FakeSpeechHelper:
    """Stand-in for the lite session's LocalLiveSession helper."""

    def __init__(self):
        self._last_tts_rung = None
        self.rung = None
        self.calls = []

    async def _speak(self, text):
        self.calls.append(text)
        self._last_tts_rung = self.rung


class LiteSpeakNoteTests(unittest.IsolatedAsyncioTestCase):
    """The F2 note on lite replies (same rule, lite _speak)."""

    def _session(self, rung):
        session = lite_mod.LiteLiveSession()
        helper = _FakeSpeechHelper()
        helper.rung = rung
        session._ensure_speech_helper = lambda: helper
        heard = []
        session.on_transcript = (
            lambda role, text: heard.append((role, text)))
        return session, helper, heard

    async def test_text_only_lite_reply_gets_the_note(self):
        session, _helper, heard = self._session(None)
        note = ("Voice is still downloading — VYUK answers in text "
                "until it lands.")
        with mock.patch.object(degradation, "voice_downloading_note",
                               return_value=note):
            await session._speak("It's three o'clock.")
        self.assertEqual([("assistant", note)], heard)

    async def test_spoken_lite_reply_gets_no_note(self):
        session, _helper, heard = self._session("piper")
        with mock.patch.object(degradation, "voice_downloading_note",
                               return_value="Voice is still downloading."):
            await session._speak("It's three o'clock.")
        self.assertEqual([], heard)

    async def test_getting_ready_line_is_not_double_noted(self):
        session, _helper, heard = self._session(None)
        with mock.patch.object(degradation, "voice_downloading_note",
                               return_value="Voice is still downloading."):
            await session._speak(
                "I'm still getting myself ready. I can already check "
                "the time and your system, and open apps.")
        self.assertEqual([], heard)

class QuotaSentenceTests(unittest.TestCase):
    """D3: the quota sentence exists, is one sentence everywhere,
    and the GGUF background fetch triggers via the fallback path.

    Correction to the plan's premise (verified in code): the
    "midnight Pacific" sentence WAS found — it is
    QUOTA_FALLBACK_MESSAGE (Commercial Phase 4), the single
    sentence the FALLBACK status, the GUI's friendly fallback
    line, and the Settings truth line all share. Nothing is
    rewritten here; the sentence is pinned, and the fetch chain
    is proved instead."""

    def test_pinned_sentence_names_midnight_pacific(self):
        self.assertEqual(
            "the free cloud allowance is used up; on-device brain "
            "until it resets at midnight Pacific",
            bsc.QUOTA_FALLBACK_MESSAGE)

    def test_quota_message_is_the_pinned_sentence_for_gemini_groq(self):
        for provider in (None, "gemini", "groq"):
            self.assertEqual(bsc.QUOTA_FALLBACK_MESSAGE,
                             bsc.quota_fallback_message(provider))

    def test_byok_quota_promises_no_day_boundary(self):
        message = bsc.quota_fallback_message("openai")
        self.assertIn("rate limit was hit", message)
        self.assertNotIn("midnight", message)
        self.assertIn("try again shortly", message)

    def test_gui_renders_the_same_sentence_for_the_user(self):
        from gui.window_widgets_helpers import _friendly_fallback
        rendered = _friendly_fallback(bsc.QUOTA_FALLBACK_MESSAGE)
        self.assertIn("midnight Pacific", rendered)
        self.assertIn("I've switched to the on-device brain",
                      rendered)
        self.assertIn("try the cloud again tomorrow", rendered)


class QuotaFallbackTriggerTests(_GuardedCase,
                                unittest.IsolatedAsyncioTestCase):
    """Quota exhaustion -> fallback -> lite session -> the GGUF
    background fetch actually starts."""

    async def test_quota_fallback_starts_lite_and_kicks_downloads(self):
        proxy = bsc.BrainSessionCoreMixin()
        proxy._engine = Engine.GEMINI
        proxy._quota_exhausted = True
        proxy._quota_fallback_done = False
        proxy._quota_exhausted_day = "2026-12-07"
        proxy._quota_exhausted_provider = "gemini"
        proxy._stop_requested = False
        proxy._inner = None
        proxy._last_status = None
        proxy._saw_connected = True
        statuses = []
        proxy.on_status_change = statuses.append
        proxy.on_transcript = None
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        proxy._quota_state_path = str(
            pathlib.Path(tmp.name) / "cloud_quota_blocked.json")
        lite = lite_mod.LiteLiveSession()
        fake_downloads = mock.Mock()
        fake_downloads.is_running.return_value = False
        fake_downloads.start.return_value = True
        with mock.patch.object(assets_mod, "brain_ready",
                               return_value=False), \
             mock.patch.object(assets_mod, "whisper_ready",
                               return_value=False), \
             mock.patch.object(assets_mod, "voice_ready",
                               return_value=False), \
             mock.patch.object(assets_mod, "downloads",
                               fake_downloads), \
             mock.patch.object(
                 bsc.BrainSessionCoreMixin, "_build_local_inner",
                 return_value=lite):
            task = asyncio.create_task(
                proxy._maybe_fallback_to_local(None))
            await asyncio.sleep(0.5)
            # The lite session kicked the background pack download
            # (the GGUF fetch runs inside ensure_local_assets,
            # step 3 — see EnsureGgufFetchTests).
            self.assertTrue(fake_downloads.start.called)
            lite.stop()
            await asyncio.wait_for(task, timeout=5)
        # The user saw the pinned sentence, and the proxy
        # recorded it as the fallback reason.
        self.assertIn(
            "FALLBACK: " + bsc.QUOTA_FALLBACK_MESSAGE, statuses)
        self.assertEqual(bsc.QUOTA_FALLBACK_MESSAGE,
                         proxy._fallback_reason)
        self.assertIs(proxy._engine, Engine.LOCAL)
        # The blocked day was persisted (the next start skips
        # the cloud outright instead of hitting the 429 again).
        state = json.loads(
            pathlib.Path(proxy._quota_state_path).read_text(
                encoding="utf-8"))
        self.assertEqual("2026-12-07",
                         state["providers"]["gemini"])


class EnsureGgufFetchTests(_GuardedCase):
    """ensure_local_assets step 3 fetches the GGUF when the brain
    is missing (the fetch the quota fallback triggers), and never
    raises when the network is dead (offline first run).

    Session-design Fix C (2026-12-08): step 3 is gated on the
    recorded brain-download consent, so these download-path tests
    patch consent to 'accepted' — the gate itself (needed /
    declined-today never downloading) is covered in
    tests/test_session_design_fixes.py.
    """

    def _run_ensure(self, download_file):
        landed = {"done": False}

        def fake_download(*args, **kwargs):
            result = download_file(*args, **kwargs)
            if result is None:
                landed["done"] = True
            return result

        with mock.patch.object(
                ensure_mod, "brain_consent_status",
                return_value="accepted"), \
             mock.patch.object(
                ensure_mod, "_fetch_whisper_weights",
                lambda emit: None), \
             mock.patch.object(ensure_mod, "kokoro_ready",
                               return_value=True), \
             mock.patch.object(ensure_mod, "_fetch_wake_model",
                               lambda emit, ce: None), \
             mock.patch.object(ensure_mod, "_fetch_piper_voice",
                               lambda emit, ce: None), \
             mock.patch.object(
                 ensure_mod, "model_ready",
                 side_effect=lambda: landed["done"]), \
             mock.patch.object(ensure_mod, "_fetch_vlm_model",
                               lambda emit, ce: None), \
             mock.patch.object(ensure_mod, "download_file",
                               side_effect=fake_download):
            return ensure_mod._ensure_local_assets_serialized(
                lambda line: None, None)

    def test_missing_brain_downloads_the_effective_tier_gguf(self):
        tier_name, tier = assets_mod.model_tier_for(
            assets_mod.effective_model_file())
        self.assertIsNotNone(
            tier, "the effective model must be a downloadable tier")
        calls = []

        def fake_download(url, dest, emit, label, cancel_event,
                          progress_asset=None):
            calls.append({"url": url, "dest": str(dest),
                          "label": label})
            return None

        lines = self._run_ensure(fake_download)
        gguf = [c for c in calls if c["url"] == tier["url"]]
        self.assertEqual(1, len(gguf),
                         "the GGUF tier URL must be fetched once: "
                         f"calls={calls}")
        self.assertTrue(gguf[0]["dest"].endswith(tier["file"]))
        self.assertIn(f"Brain model ready ({tier['label']}",
                      " ".join(lines))

    def test_dead_network_is_error_lines_never_an_exception(self):
        import urllib.error

        def dead_download(url, dest, emit, label, cancel_event,
                          progress_asset=None):
            raise urllib.error.URLError("offline")

        lines = self._run_ensure(dead_download)  # must not raise
        self.assertTrue(any(line.startswith("ERROR:") for line in lines),
                        f"offline must surface as ERROR lines: {lines}")


class CanServeTests(unittest.TestCase):
    """can_serve()'s OAuth sign-in (Phase 3 decision: DOCUMENT —
    the code already accepts it; the plan's §4 claim that it
    checks a legacy API key only was stale since Phase 11)."""

    def test_gemini_serves_on_oauth_sign_in_alone(self):
        result = eh.can_serve("gemini", gemini_key_present=False,
                              gemini_oauth_signed_in=True)
        self.assertTrue(result["ok"])
        self.assertEqual("model", result["serves"])
        self.assertEqual(["gemini OAuth sign-in"], result["checked"])
        self.assertIn("signed in with Google", result["reason"])

    def test_gemini_key_alone_does_not_serve(self):
        result = eh.can_serve("gemini", gemini_key_present=True,
                              gemini_oauth_signed_in=False)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["serves"])
        self.assertIn("Google sign-in", result["reason"])

    def test_gemini_unservable_with_neither(self):
        result = eh.can_serve("gemini", gemini_key_present=False,
                              gemini_oauth_signed_in=False)
        self.assertFalse(result["ok"])
        self.assertIsNone(result["serves"])
        self.assertIn("not signed in with Google", result["reason"])

    def test_local_is_always_servable_lite_without_a_model(self):
        result = eh.can_serve("local", local_model_ready=False)
        self.assertTrue(result["ok"])
        self.assertEqual("lite", result["serves"])

    def test_ollama_needs_only_a_configured_host_not_reachability(self):
        ok = eh.can_serve("local", local_backend="ollama",
                          ollama_host="http://localhost:11434")
        self.assertTrue(ok["ok"])
        self.assertIn("reachability is checked at connect",
                      ok["reason"])
        missing = eh.can_serve("local", local_backend="ollama",
                               ollama_host="")
        self.assertFalse(missing["ok"])

    def test_configured_wiring_passes_the_oauth_sign_in_through(self):
        from core import config as _config_mod
        with mock.patch.object(_config_mod.config, "api_key", ""), \
             mock.patch.object(_config_mod.config, "groq_api_key", ""), \
             mock.patch.object(_config_mod.config, "local_backend",
                               "builtin"), \
             mock.patch.object(_config_mod.config, "ollama_host", ""), \
             mock.patch("core.config.resolve_provider_key",
                        return_value=("", None)), \
             mock.patch("core.gemini_oauth.is_signed_in",
                        return_value=True), \
             mock.patch("core.voice.local_assets.brain_ready",
                        return_value=False):
            result = eh.can_serve_configured("gemini")
        self.assertTrue(result["ok"])
        self.assertEqual(["gemini OAuth sign-in"], result["checked"])


class OllamaOfflineTests(unittest.IsolatedAsyncioTestCase):
    """The Ollama backend refuses honestly when its server is
    unreachable (matrix cell (d))."""

    async def test_unreachable_ollama_is_an_error_not_a_hang(self):
        talker = _Talker()
        statuses = []
        talker.on_status_change = statuses.append
        with mock.patch.object(
                talker, "_fetch_tags",
                side_effect=ConnectionError("refused")):
            self.assertFalse(await talker._check_ollama())
        self.assertTrue(any("Local brain offline" in s
                            and "Ollama running" in s for s in statuses),
                        f"statuses={statuses}")


class OnboardingWakeRowTests(unittest.TestCase):
    """The F3 wake row on the wizard mic page: the download status
    line carries the wake-word message (setup/status rows only —
    the dialog itself is never constructed here)."""

    def setUp(self):
        if not _QT or PagesMixin is None or _facade is None:
            self.skipTest("Qt / onboarding import unavailable")

    def _status_text(self, progress, wake_note):
        label = mock.Mock()
        label_text = []

        def _set_text(text):
            label_text.append(text)

        label.setText = _set_text
        label.setVisible = mock.Mock()
        fake_self = _types_mod.SimpleNamespace(_download_status=label)
        fake_assets = _types_mod.SimpleNamespace(
            pack_progress=lambda: progress)
        fake_deg = _types_mod.SimpleNamespace(
            wake_word_note=lambda: wake_note)
        with mock.patch.object(_facade, "local_assets",
                               fake_assets), \
             mock.patch.object(_facade, "degradation", fake_deg):
            PagesMixin._refresh_download_status(fake_self)
        return "".join(label_text)

    def test_downloading_status_carries_the_wake_message(self):
        text = self._status_text(
            {"complete": False,
             "stages": [{"stage": "voice", "state": "downloading",
                         "done_bytes": 100_000_000,
                         "total_bytes": 337_000_000}]},
            "The wake word ('Hey VYUK') is still downloading — "
            "press the mic button to talk for now.")
        self.assertIn("Downloading in the background", text)
        self.assertIn("100 MB of 337 MB", text)
        self.assertIn("wake word", text)
        self.assertIn("mic button", text)

    def test_no_wake_note_leaves_the_status_line_unchanged(self):
        text = self._status_text(
            {"complete": False,
             "stages": [{"stage": "voice", "state": "downloading",
                         "done_bytes": 100_000_000,
                         "total_bytes": 337_000_000}]},
            "")
        self.assertIn("Downloading in the background", text)
        self.assertNotIn("wake word", text)

    def test_complete_pack_hides_the_status_line(self):
        label = mock.Mock()
        fake_self = _types_mod.SimpleNamespace(_download_status=label)
        fake_assets = _types_mod.SimpleNamespace(
            pack_progress=lambda: {"complete": True, "stages": []})
        with mock.patch.object(_facade, "local_assets", fake_assets):
            PagesMixin._refresh_download_status(fake_self)
        label.setVisible.assert_called_with(False)


if __name__ == "__main__":
    unittest.main()
