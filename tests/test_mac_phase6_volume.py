"""Mac Phase 6, Group A — Volume + Tesseract + TTS languages.

Volume: the macOS master volume through CoreAudio (pyobjc) —
``core/platform/_macos_audio.py`` — wired into
``core/desktop/volume_control.py`` on darwin, with the D-MAC-9
master-only rule (per-app requests change the master and say
so once per session). Tesseract: the D-MAC-8 bundled binary is
already the first resolution rung (Phase 2); this file pins the
refusal naming the missing binary on darwin. TTS: the NSSpeech
rung speaks the reply's language, declines when this Mac has
no voice for it, and never claims a success it did not get.

No Mac exists (D-MAC-6), so every live behaviour is proved
against faked seams only: a fake ``CoreAudio`` module in
``sys.modules`` (same call shape as the real pyobjc binding —
see ``_macos_audio``'s docstring for the metadata grounding),
a fake ``pyttsx3`` (same Voice/driver shape as the real
2.90/2.99 nsss driver), and ``sys.platform`` patched to
``"darwin"`` per test (monkeypatch reverts it — the Phase 4
darwin-env leak was a module-level patch left behind; these
are all per-test). Windows behaviour is pinned by the same
tests where it shares a seam (injected backends, the
non-darwin Tesseract refusal, the SAPI chain names in the
Phase 2 suite).
"""

from __future__ import annotations

import asyncio
import struct
import sys
import types

import pytest

from core.desktop import volume_control
from core.desktop.control_plus_volume_network import set_volume_level
from core.desktop.control_system import ocr_screen, ocr_words_native
from core.platform import _macos_audio
from core.platform._macos_audio import (
    CoreAudioBackend,
    CoreAudioUnavailable,
    load_core_audio,
)
from core.skills_media_audio import app_volume
from core.skills_media_audio import set_volume_backend
from core.voice import local_assets
from core.voice import local_assets_tesseract
from core.voice.local_client_speech import LocalLiveSessionSpeechMixin
from core.voice.local_client_voices import (
    LocalLiveSessionVoicesMixin,
    nsspeech_voice_for_language,
)


# ----------------------------------------------------------------------
# Fake CoreAudio (pyobjc shape)
# ----------------------------------------------------------------------

class _FakeCoreAudio(types.ModuleType):
    """A CoreAudio stand-in: the same call shape as the real
    pyobjc binding (AudioObjectGetPropertyData returns
    ``(status, size, data)`` per the binding metadata), holding
    a volume/mute state the tests can read back. ``master_
    settable`` / ``master_readable`` / ``master_mute_readable``
    model devices that do not expose a master element, so the
    channel fallbacks are exercised."""

    kAudioObjectSystemObject = 0
    kAudioHardwarePropertyDefaultOutputDevice = 1
    kAudioObjectPropertyScopeGlobal = 2
    kAudioObjectPropertyScopeOutput = 3
    kAudioObjectPropertyElementMaster = 0
    kAudioDevicePropertyVolumeScalar = 4
    kAudioDevicePropertyMute = 5

    def __init__(self, volume=0.5, muted=False, master_settable=True,
                 master_readable=True, master_mute_readable=True,
                 device_id=7, get_shape=3):
        super().__init__("CoreAudio")
        self.volume = volume
        self.muted = muted
        self.master_settable = master_settable
        self.master_readable = master_readable
        self.master_mute_readable = master_mute_readable
        self.device_id = device_id
        self.get_shape = get_shape
        self.channel_volumes = {1: volume, 2: volume}
        self.channel_mutes = {1: muted, 2: muted}
        self.get_calls = []
        self.set_calls = []
        self.settable_calls = []
        self.fail_get_status = 0
        self.fail_set_status = 0

    def AudioObjectPropertyAddress(self, selector, scope, element):
        return (selector, scope, element)

    def _get_result(self, payload: bytes):
        if self.get_shape == 2:
            return (0, payload)
        return (0, len(payload), payload)

    def AudioObjectGetPropertyData(self, obj_id, address, qsize, qdata,
                                   size, out):
        self.get_calls.append((obj_id, address, size))
        selector, _scope, element = address
        if self.fail_get_status:
            return (self.fail_get_status, size, b"")
        if selector == self.kAudioHardwarePropertyDefaultOutputDevice:
            return self._get_result(struct.pack("I", self.device_id))
        if selector == self.kAudioDevicePropertyVolumeScalar:
            if element == 0 and not self.master_readable:
                return (9999, size, b"")
            value = (self.volume if element == 0
                     else self.channel_volumes.get(element, self.volume))
            return self._get_result(struct.pack("f", value))
        if selector == self.kAudioDevicePropertyMute:
            if element == 0 and not self.master_mute_readable:
                return (9999, size, b"")
            value = (self.muted if element == 0
                     else self.channel_mutes.get(element, self.muted))
            return self._get_result(struct.pack("I", 1 if value else 0))
        return (9999, size, b"")

    def AudioObjectSetPropertyData(self, obj_id, address, qsize, qdata,
                                   size, payload):
        self.set_calls.append((obj_id, address, size, bytes(payload)))
        if self.fail_set_status:
            return self.fail_set_status
        selector, _scope, element = address
        if selector == self.kAudioDevicePropertyVolumeScalar:
            value = struct.unpack("f", bytes(payload)[:4])[0]
            if element == 0:
                self.volume = value
                self.channel_volumes[1] = value
                self.channel_volumes[2] = value
            else:
                self.channel_volumes[element] = value
            return 0
        if selector == self.kAudioDevicePropertyMute:
            flag = bool(struct.unpack("I", bytes(payload)[:4])[0])
            if element == 0:
                self.muted = flag
                self.channel_mutes[1] = flag
                self.channel_mutes[2] = flag
            else:
                self.channel_mutes[element] = flag
            return 0
        return 9999

    def AudioObjectIsPropertySettable(self, obj_id, address):
        self.settable_calls.append((obj_id, address))
        selector, _scope, element = address
        if (selector == self.kAudioDevicePropertyVolumeScalar
                and element == 0):
            return (0, self.master_settable)
        return (0, True)


@pytest.fixture
def darwin_coreaudio(monkeypatch):
    """darwin + a fake CoreAudio module + a fresh master-only
    note flag. Returns the fake."""
    fake = _FakeCoreAudio()
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "CoreAudio", fake)
    monkeypatch.setattr(volume_control, "_MAC_MASTER_ONLY_TOLD", False)
    return fake


@pytest.fixture
def darwin_no_coreaudio(monkeypatch):
    """darwin with NO CoreAudio module at all (pyobjc missing)."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.delitem(sys.modules, "CoreAudio", raising=False)
    monkeypatch.setattr(volume_control, "_MAC_MASTER_ONLY_TOLD", False)


@pytest.fixture
def no_injected_backend(monkeypatch):
    """The app_volume tool's injected-backend seam at None, so
    the darwin leg (not the fake backend) runs."""
    import core.skills_media_audio as media_audio

    monkeypatch.setattr(media_audio, "_volume_backend", None)
    monkeypatch.setattr(volume_control, "_MAC_MASTER_ONLY_TOLD", False)


# ----------------------------------------------------------------------
# CoreAudio loader + backend (fake framework)
# ----------------------------------------------------------------------

def test_load_core_audio_off_darwin_is_unavailable():
    """Off macOS the loader refuses before importing anything —
    importing _macos_audio itself never touches CoreAudio."""
    assert volume_control._is_darwin() is False
    with pytest.raises(CoreAudioUnavailable) as exc:
        load_core_audio()
    assert "only available on macOS" in exc.value.detail


def test_load_core_audio_darwin_missing_module(darwin_no_coreaudio):
    with pytest.raises(CoreAudioUnavailable) as exc:
        load_core_audio()
    assert "not available" in exc.value.detail


def test_load_core_audio_darwin_missing_symbol(monkeypatch):
    """A partial framework fails naming the missing symbol,
    not with an AttributeError mid-call."""
    monkeypatch.setattr(sys, "platform", "darwin")
    fake = _FakeCoreAudio()
    # The constants live on the class; remove one there (the
    # patch reverts after the test).
    monkeypatch.delattr(_FakeCoreAudio, "kAudioDevicePropertyMute")
    monkeypatch.setitem(sys.modules, "CoreAudio", fake)
    with pytest.raises(CoreAudioUnavailable) as exc:
        load_core_audio()
    assert "kAudioDevicePropertyMute" in exc.value.detail


def test_load_core_audio_darwin_returns_fake(darwin_coreaudio):
    assert load_core_audio() is darwin_coreaudio


def test_backend_master_reads_volume_and_mute(darwin_coreaudio):
    be = CoreAudioBackend(core_audio=darwin_coreaudio)
    assert be.master() == {"volume": 0.5, "muted": False}
    # The default device was resolved first (system object +
    # default-output selector).
    assert darwin_coreaudio.get_calls[0][1][0] == (
        _FakeCoreAudio.kAudioHardwarePropertyDefaultOutputDevice)


def test_backend_set_master_volume_reads_back(darwin_coreaudio):
    be = CoreAudioBackend(core_audio=darwin_coreaudio)
    be.set_master_volume(0.75)
    assert darwin_coreaudio.volume == pytest.approx(0.75)
    assert be.master()["volume"] == pytest.approx(0.75)
    # The set went to the master element (0), not a channel.
    assert any(call[1][2] == 0
               for call in darwin_coreaudio.set_calls
               if call[1][0] == _FakeCoreAudio.kAudioDevicePropertyVolumeScalar)


def test_backend_set_master_mute(darwin_coreaudio):
    be = CoreAudioBackend(core_audio=darwin_coreaudio)
    be.set_master_mute(True)
    assert darwin_coreaudio.muted is True
    assert be.master()["muted"] is True
    be.set_master_mute(False)
    assert be.master()["muted"] is False


def test_backend_master_volume_falls_back_to_channels(monkeypatch):
    """A device with no readable master scalar reads the mean
    of channels 1 and 2 instead of failing."""
    monkeypatch.setattr(sys, "platform", "darwin")
    fake = _FakeCoreAudio(master_readable=False)
    fake.channel_volumes = {1: 0.4, 2: 0.6}
    be = CoreAudioBackend(core_audio=fake)
    assert be.master()["volume"] == pytest.approx(0.5)


def test_backend_set_falls_back_to_channels(monkeypatch):
    """A device with no settable master scalar sets channels 1
    and 2 — never the master element, and both must land."""
    monkeypatch.setattr(sys, "platform", "darwin")
    fake = _FakeCoreAudio(master_settable=False)
    be = CoreAudioBackend(core_audio=fake)
    be.set_master_volume(0.3)
    assert fake.channel_volumes == {1: pytest.approx(0.3),
                                    2: pytest.approx(0.3)}
    assert not any(call[1][2] == 0
                   for call in fake.set_calls
                   if call[1][0] ==
                   _FakeCoreAudio.kAudioDevicePropertyVolumeScalar)


def test_backend_mute_falls_back_to_channel(monkeypatch):
    """A device with no readable master mute reads channel 1."""
    monkeypatch.setattr(sys, "platform", "darwin")
    fake = _FakeCoreAudio(master_mute_readable=False)
    fake.channel_mutes = {1: True, 2: False}
    be = CoreAudioBackend(core_audio=fake)
    assert be.master()["muted"] is True


def test_backend_two_tuple_get_shape(monkeypatch):
    """A pyobjc version returning (status, data) instead of
    (status, size, data) still reads correctly."""
    monkeypatch.setattr(sys, "platform", "darwin")
    fake = _FakeCoreAudio(get_shape=2)
    be = CoreAudioBackend(core_audio=fake)
    assert be.master()["volume"] == pytest.approx(0.5)


def test_backend_failed_get_is_unavailable(monkeypatch):
    """A non-zero OSStatus is an honest failure naming the
    status — never a stale or zero volume."""
    monkeypatch.setattr(sys, "platform", "darwin")
    fake = _FakeCoreAudio()
    fake.fail_get_status = 0x77686F3F  # 'who?' — the classic refusal
    be = CoreAudioBackend(core_audio=fake)
    with pytest.raises(CoreAudioUnavailable) as exc:
        be.master()
    assert "77686f3f" in exc.value.detail.lower()


def test_backend_failed_set_is_unavailable(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    fake = _FakeCoreAudio()
    fake.fail_set_status = 0x77686F3F
    be = CoreAudioBackend(core_audio=fake)
    with pytest.raises(CoreAudioUnavailable):
        be.set_master_volume(0.5)


def test_backend_has_no_sessions(monkeypatch):
    """D-MAC-9: sessions() is empty, and the session methods
    refuse with the reason instead of pretending a session."""
    monkeypatch.setattr(sys, "platform", "darwin")
    be = CoreAudioBackend(core_audio=_FakeCoreAudio())
    assert be.sessions() == []
    with pytest.raises(CoreAudioUnavailable) as exc:
        be.session_volume("anything")
    assert "no per-app audio sessions" in exc.value.detail


# ----------------------------------------------------------------------
# volume_control darwin wiring
# ----------------------------------------------------------------------

def test_engine_status_names_coreaudio_on_darwin(darwin_coreaudio):
    status = volume_control.engine_status()
    assert status == {"available": True, "backend": "coreaudio",
                      "error": None}
    assert volume_control.engine_available() is True


def test_engine_status_darwin_without_coreaudio(darwin_no_coreaudio):
    status = volume_control.engine_status()
    assert status["available"] is False
    assert status["backend"] is None
    assert "CoreAudio" in status["error"]


def test_master_volume_via_wrapper_on_darwin(darwin_coreaudio):
    assert volume_control.master_volume() == {
        "ok": True, "volume": 50, "muted": False, "reason": ""}


def test_set_master_volume_via_wrapper_on_darwin(darwin_coreaudio):
    result = volume_control.set_master_volume(40)
    assert result == {"ok": True, "volume": 40, "muted": False,
                      "reason": ""}
    assert darwin_coreaudio.volume == pytest.approx(0.4)


def test_master_mute_via_wrapper_on_darwin(darwin_coreaudio):
    result = volume_control.master_mute(True)
    assert result == {"ok": True, "volume": 50, "muted": True,
                      "reason": ""}


def test_set_master_volume_failure_is_honest(darwin_coreaudio):
    """A device that refuses the set reports the failure — the
    wrapper's read-back comparison is the second net, but the
    backend refusal must already fail, never claim success."""
    darwin_coreaudio.fail_set_status = 0x77686F3F
    result = volume_control.set_master_volume(40)
    assert result["ok"] is False
    assert "refused" in result["reason"]


def test_list_sessions_on_darwin_has_no_sessions(darwin_coreaudio):
    """macOS has no per-app list: an honest refusal naming the
    master volume, not an empty list pretending nothing plays."""
    result = volume_control.list_sessions()
    assert result["ok"] is False
    assert result["sessions"] == []
    assert "no per-app audio sessions" in result["reason"]
    assert "master volume is 50%" in result["reason"]


def test_set_app_volume_on_darwin_applies_to_master(darwin_coreaudio):
    """D-MAC-9: a per-app set changes the master volume, and the
    first call carries the master-only note in reason."""
    result = volume_control.set_app_volume(name="chrome", level=40)
    assert result["ok"] is True
    assert result["volume"] == 40
    assert result["name"] == "chrome"
    assert "master-only" in result["reason"]
    assert darwin_coreaudio.volume == pytest.approx(0.4)


def test_set_app_volume_note_once_per_session(darwin_coreaudio):
    """The note is said once per session, never per call — the
    second set applies to master with an empty reason."""
    first = volume_control.set_app_volume(name="chrome", level=40)
    second = volume_control.set_app_volume(name="spotify", level=60)
    assert first["reason"] != ""
    assert "master-only" in first["reason"]
    assert second["ok"] is True
    assert second["reason"] == ""
    assert second["volume"] == 60


def test_set_app_volume_failure_does_not_spend_note(darwin_coreaudio):
    """A failed set does not consume the note — the next
    attempt still says it."""
    darwin_coreaudio.fail_set_status = 0x77686F3F
    failed = volume_control.set_app_volume(name="chrome", level=40)
    assert failed["ok"] is False
    darwin_coreaudio.fail_set_status = 0
    ok = volume_control.set_app_volume(name="chrome", level=40)
    assert ok["ok"] is True
    assert "master-only" in ok["reason"]


def test_set_app_volume_mute_on_darwin(darwin_coreaudio):
    result = volume_control.set_app_volume(name="chrome", mute=True)
    assert result["ok"] is True
    assert result["muted"] is True
    assert darwin_coreaudio.muted is True


def test_set_app_volume_needs_a_target_on_darwin(darwin_coreaudio):
    """The wrapper's identity contract holds on macOS too: no
    app named and no pid is a refusal, not a master change."""
    result = volume_control.set_app_volume(level=40)
    assert result["ok"] is False
    assert "Name one app" in result["reason"]
    assert darwin_coreaudio.volume == pytest.approx(0.5)


def test_injected_backend_wins_on_darwin(monkeypatch):
    """An explicitly injected backend IS the engine under test —
    the darwin master-only branch never runs for it, so the
    fake-backend suites keep the session-identity behaviour
    byte-identical on darwin too."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "CoreAudio", _FakeCoreAudio())

    class _FakeSessions:
        def sessions(self):
            return [{"key": "k", "pid": 11, "name": "chrome.exe",
                     "volume": 0.5, "muted": False, "state": "active"}]

        def session_volume(self, key):
            return 0.5

        def session_muted(self, key):
            return False

        def set_session_volume(self, key, fraction):
            pass

        def set_session_mute(self, key, muted):
            pass

        def master(self):
            return {"volume": 0.5, "muted": False}

        def set_master_volume(self, fraction):
            pass

        def set_master_mute(self, muted):
            pass

    fake = _FakeSessions()
    result = volume_control.set_app_volume(
        name="chrome", level=50, backend=fake)
    assert result["ok"] is True
    assert result["reason"] == ""  # no master-only note: real sessions
    listed = volume_control.list_sessions(backend=fake)
    assert listed["ok"] is True
    assert listed["sessions"][0]["name"] == "chrome.exe"


# ----------------------------------------------------------------------
# set_volume_level (the exact-level tool) on darwin
# ----------------------------------------------------------------------

def test_set_volume_level_on_darwin(darwin_coreaudio):
    out = set_volume_level(40)
    assert out == ("Volume set to exactly 40% (read back from the "
                   "device to confirm).")
    assert darwin_coreaudio.volume == pytest.approx(0.4)


def test_set_volume_level_clamp_disclosed_on_darwin(darwin_coreaudio):
    out = set_volume_level(150)
    assert out.startswith("Volume set to exactly 100%")
    assert "clamped to the 0–100 range" in out


def test_set_volume_level_darwin_without_coreaudio(darwin_no_coreaudio):
    out = set_volume_level(40)
    assert "CoreAudio" in out
    assert "not changed" not in out  # the reason names the engine


def test_set_volume_level_non_windows_unchanged(monkeypatch):
    """Linux (no darwin branch, no Windows) keeps its honest
    refusal byte-identical."""
    monkeypatch.setattr(sys, "platform", "linux")
    out = set_volume_level(40)
    assert out == ("Exact volume level needs Windows audio endpoints "
                   "(pycaw) — this system is not Windows, so the volume "
                   "was not changed.")


# ----------------------------------------------------------------------
# app_volume tool on darwin
# ----------------------------------------------------------------------

def test_app_volume_list_on_darwin_reports_master(
        darwin_coreaudio, no_injected_backend):
    out = app_volume()
    assert out.startswith("Master volume is 50%.")
    assert "master-only" in out


def test_app_volume_list_note_once_per_session(
        darwin_coreaudio, no_injected_backend):
    first = app_volume()
    second = app_volume()
    assert "master-only" in first
    assert "master-only" not in second
    assert second == "Master volume is 50%."


def test_app_volume_read_named_app_on_darwin(
        darwin_coreaudio, no_injected_backend):
    """A named app's read is the master volume — the note says
    why, once."""
    out = app_volume("chrome")
    assert out.startswith("Master volume is 50%.")
    assert "master-only" in out


def test_app_volume_set_on_darwin_is_master(
        darwin_coreaudio, no_injected_backend):
    out = app_volume("chrome", level=40)
    assert out == ("Master volume set to 40%. On this Mac, volume "
                   "is master-only: macOS has no per-app volume "
                   "control.")
    assert darwin_coreaudio.volume == pytest.approx(0.4)


def test_app_volume_set_mute_on_darwin(
        darwin_coreaudio, no_injected_backend):
    out = app_volume("chrome", mute=True)
    assert out.startswith("Master volume muted.")
    assert darwin_coreaudio.muted is True


def test_app_volume_second_set_has_no_note(
        darwin_coreaudio, no_injected_backend):
    app_volume("chrome", level=40)
    out = app_volume("spotify", level=60)
    assert out == "Master volume set to 60%."
    assert darwin_coreaudio.volume == pytest.approx(0.6)


def test_app_volume_note_shared_across_modes(
        darwin_coreaudio, no_injected_backend):
    """The note is shared across list/read/set: a list spends
    it, so a later set does not repeat it."""
    app_volume()
    out = app_volume("chrome", level=40)
    assert out == "Master volume set to 40%."


def test_app_volume_darwin_without_coreaudio(
        darwin_no_coreaudio, no_injected_backend):
    out = app_volume()
    assert "CoreAudio" in out


def test_app_volume_injected_backend_wins_on_darwin(monkeypatch):
    """With a fake backend injected, the tool keeps the Windows
    per-app behaviour even on darwin (the injected backend is
    the engine under test)."""
    monkeypatch.setattr(sys, "platform", "darwin")

    class _FakeSessions:
        def sessions(self):
            return [{"key": "k", "pid": 11, "name": "chrome.exe",
                     "volume": 0.5, "muted": False, "state": "active"}]

        def session_volume(self, key):
            return 0.5

        def session_muted(self, key):
            return False

        def set_session_volume(self, key, fraction):
            pass

        def set_session_mute(self, key, muted):
            pass

        def master(self):
            return {"volume": 0.5, "muted": False}

        def set_master_volume(self, fraction):
            pass

        def set_master_mute(self, muted):
            pass

    set_volume_backend(_FakeSessions())
    try:
        out = app_volume("chrome")
        assert out == "chrome.exe is at 50%."
    finally:
        set_volume_backend(None)


# ----------------------------------------------------------------------
# Tesseract: the refusal names the missing binary (darwin)
# ----------------------------------------------------------------------

def test_tesseract_missing_reason_names_binary_on_darwin(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    reason = local_assets_tesseract.tesseract_missing_reason()
    assert "assets/ocr/tesseract" in reason
    assert "/opt/homebrew/bin/tesseract" in reason
    assert "/usr/local/bin/tesseract" in reason
    assert "Mac installer" in reason


def test_tesseract_missing_reason_click_by_text_on_darwin(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    reason = local_assets_tesseract.tesseract_missing_reason(
        "Click-by-text")
    assert reason.startswith("Click-by-text isn't set up")
    assert "assets/ocr/tesseract" in reason


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_tesseract_missing_reason_unchanged_off_darwin(platform,
                                                       monkeypatch):
    """Off darwin the refusal is the pre-existing sentence,
    byte-identical — Windows/Linux behaviour does not change."""
    monkeypatch.setattr(sys, "platform", platform)
    assert local_assets_tesseract.tesseract_missing_reason() == (
        "Text reading isn't set up on this machine yet — the OCR "
        "engine that comes with VYUK isn't in place. It arrives "
        "with the installer; nothing for you to download.")


def _fake_pytesseract(monkeypatch):
    fake = types.ModuleType("pytesseract")
    fake.Output = object  # `from pytesseract import Output`
    monkeypatch.setitem(sys.modules, "pytesseract", fake)
    return fake


def test_ocr_screen_refusal_names_binary_on_darwin(monkeypatch):
    """The ocr_screen tool path refuses with the named binary
    when none resolves on darwin."""
    monkeypatch.setattr(sys, "platform", "darwin")
    _fake_pytesseract(monkeypatch)
    monkeypatch.setattr(local_assets_tesseract, "tesseract_path",
                        lambda: None)
    out = ocr_screen()
    assert "assets/ocr/tesseract" in out
    assert "Mac installer" in out


def test_ocr_screen_refusal_unchanged_on_windows(monkeypatch):
    """Same missing binary on Windows: the old sentence,
    byte-identical."""
    monkeypatch.setattr(sys, "platform", "win32")
    _fake_pytesseract(monkeypatch)
    monkeypatch.setattr(local_assets_tesseract, "tesseract_path",
                        lambda: None)
    assert ocr_screen() == (
        "Text reading isn't set up on this machine yet — the OCR "
        "engine that comes with VYUK isn't in place. It arrives "
        "with the installer; nothing for you to download.")


def test_ocr_words_native_refusal_names_binary_on_darwin(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    _fake_pytesseract(monkeypatch)
    monkeypatch.setattr(local_assets_tesseract, "tesseract_path",
                        lambda: None)
    words, error, _meta = ocr_words_native()
    assert words is None
    assert "assets/ocr/tesseract" in error


# ----------------------------------------------------------------------
# NSSpeech: per-language voices
# ----------------------------------------------------------------------

class _FakeVoice:
    def __init__(self, voice_id, languages):
        self.id = voice_id
        self.name = voice_id
        self.languages = languages


_VOICES = [
    _FakeVoice("com.apple.speech.synthesis.voice.Alex", ["en-US"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Daniel", ["en-GB"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Lekha", ["hi-IN"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Kyoko", ["ja-JP"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Tingting", ["zh-CN"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Mei-Jia", ["zh-TW"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Jorge", ["es-ES"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Paulina", ["es-MX"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Thomas", ["fr-FR"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Alice", ["it-IT"]),
    _FakeVoice("com.apple.speech.synthesis.voice.Luciana", ["pt-BR"]),
    _FakeVoice("com.apple.speech.synthesis.voice.NoLocale", []),
    _FakeVoice(None, ["hi-IN"]),
]


@pytest.mark.parametrize("code, voice_id", [
    ("en-us", "com.apple.speech.synthesis.voice.Alex"),
    ("en-gb", "com.apple.speech.synthesis.voice.Daniel"),
    ("hi", "com.apple.speech.synthesis.voice.Lekha"),
    ("ja", "com.apple.speech.synthesis.voice.Kyoko"),
    ("cmn", "com.apple.speech.synthesis.voice.Tingting"),
    ("es", "com.apple.speech.synthesis.voice.Jorge"),
    ("fr-fr", "com.apple.speech.synthesis.voice.Thomas"),
    ("it", "com.apple.speech.synthesis.voice.Alice"),
    ("pt-br", "com.apple.speech.synthesis.voice.Luciana"),
])
def test_nsspeech_voice_for_language_all_nine(code, voice_id):
    """Every language in the LANGUAGES table resolves to a voice
    carrying its locale — the exact locale wins over the bare
    language (es-ES over es-MX, zh-CN over zh-TW, en-GB over
    en-US)."""
    assert nsspeech_voice_for_language(code, _VOICES) == voice_id


def test_nsspeech_voice_language_prefix_fallback():
    """No exact locale: a voice sharing the language still
    matches (es-419 for Spanish)."""
    voices = [_FakeVoice("com.apple.voice.Paulina", ["es-419"])]
    assert nsspeech_voice_for_language(
        "es", voices) == "com.apple.voice.Paulina"


def test_nsspeech_voice_no_match_is_none():
    """An English-only Mac has no Hindi voice — None, never a
    wrong-voice pick, never the default smuggled in."""
    voices = [_FakeVoice("com.apple.speech.synthesis.voice.Alex",
                         ["en-US"])]
    assert nsspeech_voice_for_language("hi", voices) is None


def test_nsspeech_voice_unknown_code_is_none():
    assert nsspeech_voice_for_language("xx", _VOICES) is None
    assert nsspeech_voice_for_language("hi", []) is None
    assert nsspeech_voice_for_language("hi", None) is None


def test_nsspeech_voice_locale_forms_normalised():
    """Underscores and case do not matter ("pt_br" == "pt-BR",
    "PT-BR" == "pt-br")."""
    voices = [_FakeVoice("com.apple.voice.Luciana", ["pt_br"])]
    assert nsspeech_voice_for_language(
        "PT-BR", voices) == "com.apple.voice.Luciana"


# -- the rung, end to end (fake pyttsx3, darwin) ----------------------

class _FakeNSSpeechEngine:
    def __init__(self, voices, fail_run=False, fail_voices=False):
        self.voices = voices
        self.fail_run = fail_run
        self.fail_voices = fail_voices
        self.said = []
        self.stopped = 0
        self.set_properties = []

    def say(self, text):
        self.said.append(text)

    def runAndWait(self):
        if self.fail_run:
            raise RuntimeError("NSSpeech failed")

    def stop(self):
        self.stopped += 1

    def getProperty(self, name):
        if name == "voices":
            if self.fail_voices:
                raise RuntimeError("voice query broke")
            return self.voices
        raise KeyError(name)

    def setProperty(self, name, value):
        self.set_properties.append((name, value))


def _fake_pyttsx3_nsspeech(monkeypatch, voices=None, fail_run=False,
                           fail_voices=False, fail_drivers=()):
    """A fake pyttsx3 whose init records the driver names tried
    (in order) and returns an engine over `voices`."""
    calls = {"init_drivers": [], "engine": None}

    fake = types.ModuleType("pyttsx3")

    def _init(driver=None):
        calls["init_drivers"].append(driver)
        if driver in fail_drivers:
            raise ModuleNotFoundError(
                f"No module named 'pyttsx3.drivers.{driver}'")
        engine = _FakeNSSpeechEngine(
            voices if voices is not None else _VOICES,
            fail_run=fail_run, fail_voices=fail_voices)
        calls["engine"] = engine
        return engine

    fake.init = _init
    monkeypatch.setitem(sys.modules, "pyttsx3", fake)
    return calls


def test_speak_nsspeech_selects_hindi_voice(monkeypatch):
    """A Hindi reply is spoken by the Hindi voice — the voice
    is selected per language, not left to the default."""
    monkeypatch.setattr(sys, "platform", "darwin")
    calls = _fake_pyttsx3_nsspeech(monkeypatch)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(
        mixin._speak_nsspeech("नमस्ते, आप कैसे हैं")) is True
    engine = calls["engine"]
    assert engine.set_properties == [
        ("voice", "com.apple.speech.synthesis.voice.Lekha")]
    assert engine.said == ["नमस्ते, आप कैसे हैं"]
    assert calls["init_drivers"] == ["nsss"]


def test_speak_nsspeech_selects_spanish_voice(monkeypatch):
    """A Spanish reply picks the Spanish voice (stopword
    detection — the same detector the Kokoro path uses)."""
    monkeypatch.setattr(sys, "platform", "darwin")
    calls = _fake_pyttsx3_nsspeech(monkeypatch)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech(
        "Hola, muchas gracias por tu ayuda")) is True
    assert calls["engine"].set_properties == [
        ("voice", "com.apple.speech.synthesis.voice.Jorge")]


def test_speak_nsspeech_english_uses_default_voice(monkeypatch):
    """English (undetected) speaks with the engine default —
    no voice is forced."""
    monkeypatch.setattr(sys, "platform", "darwin")
    calls = _fake_pyttsx3_nsspeech(monkeypatch)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech("hello there")) is True
    assert calls["engine"].set_properties == []
    assert calls["engine"].said == ["hello there"]


def test_speak_nsspeech_declines_without_a_voice(monkeypatch, capsys):
    """No Hindi voice on this Mac: the rung declines (False —
    the chain falls through to text-only) instead of speaking
    Hindi in an English voice, and says which language it
    cannot speak."""
    monkeypatch.setattr(sys, "platform", "darwin")
    voices = [_FakeVoice("com.apple.speech.synthesis.voice.Alex",
                         ["en-US"])]
    calls = _fake_pyttsx3_nsspeech(monkeypatch, voices=voices)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(
        mixin._speak_nsspeech("नमस्ते, आप कैसे हैं")) is False
    assert calls["engine"].said == []  # never spoken
    assert "NSSpeech has no voice for Hindi" in capsys.readouterr().out


def test_speak_nsspeech_legacy_driver_fallback(monkeypatch):
    """The current driver name is tried first; a missing
    "nsss" falls back to the legacy "nsspeech" name."""
    monkeypatch.setattr(sys, "platform", "darwin")
    calls = _fake_pyttsx3_nsspeech(monkeypatch, fail_drivers=("nsss",))
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech("hello there")) is True
    assert calls["init_drivers"] == ["nsss", "nsspeech"]


def test_speak_nsspeech_both_drivers_missing_is_false(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    _fake_pyttsx3_nsspeech(monkeypatch,
                           fail_drivers=("nsss", "nsspeech"))
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech("hello there")) is False


def test_speak_nsspeech_broken_voice_query_uses_default(monkeypatch):
    """A voice query that itself fails must not mute the rung:
    the engine's default voice speaks instead. Only a PROVEN
    absence declines."""
    monkeypatch.setattr(sys, "platform", "darwin")
    calls = _fake_pyttsx3_nsspeech(monkeypatch, fail_voices=True)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(
        mixin._speak_nsspeech("नमस्ते, आप कैसे हैं")) is True
    assert calls["engine"].set_properties == []
    assert calls["engine"].said == ["नमस्ते, आप कैसे हैं"]


def test_speak_nsspeech_engine_failure_is_false(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    _fake_pyttsx3_nsspeech(monkeypatch, fail_run=True)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech("hello there")) is False


# -- _speak_chunked: no false "Spoke via nsspeech" --------------------

class _ChunkedSession(LocalLiveSessionSpeechMixin):
    """A minimal _speak_chunked holder: the PCM providers fail,
    so the darwin tail block (NSSpeech per chunk) decides."""

    def __init__(self, nsspeech_result):
        self._backend = "builtin"
        self._speaking = True
        self._running = True
        self._last_tts_rung = None
        self._speech_queue = None
        self._join_tail = None
        self._audio_manager = None
        self._karaoke_pending = None
        self._nsspeech_result = nsspeech_result
        self.nsspeech_calls = []

    async def _synthesize_kokoro(self, text, speed_mult=1.0):
        return None

    async def _synthesize_piper(self, text, speed_mult=1.0):
        return None

    async def _speak_nsspeech(self, text):
        self.nsspeech_calls.append(text)
        return self._nsspeech_result


_UNITS = [("hello world, this is a test", 1.0, 0, 0),
          ("and another sentence here", 1.0, 1, 0)]
_PAIRS = [("hello world, this is a test", "hello world, this is a test"),
          ("and another sentence here", "and another sentence here")]


def test_speak_chunked_darwin_declines_without_claim(monkeypatch, capsys):
    """Every chunk declined (no voice for the language): the
    chunked path returns False and records no rung — the old
    code printed "Spoke via nsspeech" and returned True before
    speaking anything."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "pyttsx3",
                        types.ModuleType("pyttsx3"))
    session = _ChunkedSession(nsspeech_result=False)
    ok = asyncio.run(session._speak_chunked(_UNITS, _PAIRS))
    assert ok is False
    assert session._last_tts_rung is None
    assert session.nsspeech_calls == [
        "hello world, this is a test", "and another sentence here"]
    assert "Spoke via nsspeech" not in capsys.readouterr().out


def test_speak_chunked_darwin_claims_only_when_spoken(monkeypatch, capsys):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "pyttsx3",
                        types.ModuleType("pyttsx3"))
    session = _ChunkedSession(nsspeech_result=True)
    ok = asyncio.run(session._speak_chunked(_UNITS, _PAIRS))
    assert ok is True
    assert session._last_tts_rung == "nsspeech"
    assert "Spoke via nsspeech" in capsys.readouterr().out
