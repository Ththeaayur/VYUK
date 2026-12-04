"""Mac Phase 2 — portable core (tests/test_mac_phase2_portable.py).

Covers what Phase 2 changed, headless, on Linux with the darwin
override — no real Mac exists (D-MAC-6), so a live Mac run of
voice in/out, OCR, Metal load, TCC probes and the frozen .app
stays UNVERIFIED; these tests prove the portable surface's
SHAPE: the right rungs, the right refusal sentences, the right
path resolution.

Hermetic by construction: filesystem tests use tmp_path only;
platform / frozen / sys.modules are monkeypatched; the real
~/.local/share, the real worktree data/ and the real PATH are
never touched. Resolver functions are called directly (they
read sys.platform / sys.frozen at call time), so no module
re-import is needed. Async rung tests use asyncio.run in a sync
test (test_chatfix precedent) with the mixin instantiated
directly — no session, no mic, no speakers.
"""

import asyncio
import os
import sys
import types
from pathlib import Path

import pytest

from core.google_services_helpers import _auth_detail
from core.macos_permissions import (
    mic_denied_hint,
    mic_error_is_permission_denial,
)
from core.voice.local_client_lifecycle import gpu_offload_failure_line
from core.voice.local_client_speech import _tts_chain_names
from core.voice.local_client_voices import LocalLiveSessionVoicesMixin
from core.voice import local_assets_model
from core.voice import local_assets_tesseract


# -- TTS chain names ---------------------------------------------------

@pytest.mark.parametrize(
    "backend, platform, expected",
    [
        ("builtin", "win32", ("kokoro", "piper", "sapi")),
        ("builtin", "darwin", ("kokoro", "piper", "nsspeech")),
        ("builtin", "linux", ("kokoro", "piper", "sapi")),
        ("ollama", "win32", ("piper", "sapi")),
        ("ollama", "darwin", ("piper", "nsspeech")),
        ("ollama", "linux", ("piper", "sapi")),
    ],
)
def test_tts_chain_names(backend, platform, expected):
    """The chain's last rung is the OS system voice — SAPI on
    Windows, NSSpeech on macOS — and the Windows chains are
    byte-identical to before this helper existed."""
    assert _tts_chain_names(backend, platform) == expected


def test_tts_chain_names_default_platform(monkeypatch):
    """With no platform passed, the chain follows sys.platform
    (this host is Linux, so SAPI — the rung that returns False
    off win32 and ends the chain text-only)."""
    assert _tts_chain_names("builtin") == ("kokoro", "piper", "sapi")


# -- NSSpeech rung -----------------------------------------------------

def _fake_pyttsx3(monkeypatch, fail_run=False, fail_drivers=()):
    """A fake pyttsx3 whose engine records what it was asked to
    say; optionally fails inside runAndWait (a broken NSSpeech
    engine is a missing rung, never a broken reply) or refuses
    named drivers at init (the legacy-name fallback test).
    The engine also answers getProperty("voices") (no voices —
    the Phase 2 texts are English, so no voice is ever selected)
    and records setProperty calls."""
    calls = {"init_driver": None, "said": [], "stopped": 0,
             "set_properties": []}

    class _Engine:
        def say(self, text):
            calls["said"].append(text)

        def runAndWait(self):
            if fail_run:
                raise RuntimeError("NSSpeech failed")

        def stop(self):
            calls["stopped"] += 1

        def getProperty(self, name):
            if name == "voices":
                return []
            raise KeyError(name)

        def setProperty(self, name, value):
            calls["set_properties"].append((name, value))

    fake = types.ModuleType("pyttsx3")

    def _init(driver=None):
        calls["init_driver"] = driver
        if driver in fail_drivers:
            raise ModuleNotFoundError(f"No module named 'pyttsx3.drivers.{driver}'")
        return _Engine()

    fake.init = _init
    monkeypatch.setitem(sys.modules, "pyttsx3", fake)
    return calls


def test_speak_nsspeech_darwin_speaks(monkeypatch):
    """On darwin the rung speaks through pyttsx3's NSSpeech
    driver — the CURRENT driver name ("nsss"), never the
    default. Mac Phase 6 Group A: pyttsx3 renamed the driver
    ("nsspeech" -> "nsss" in 2.90, the oldest version VYUK
    allows), so the old assertion pinned a name that raises
    ModuleNotFoundError on every allowed install."""
    monkeypatch.setattr(sys, "platform", "darwin")
    calls = _fake_pyttsx3(monkeypatch)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech("hello there")) is True
    assert calls["init_driver"] == "nsss"
    assert calls["said"] == ["hello there"]
    assert calls["stopped"] == 1


def test_speak_nsspeech_legacy_driver_fallback(monkeypatch):
    """An install whose "nsss" driver is missing still speaks
    through the legacy "nsspeech" name instead of failing."""
    monkeypatch.setattr(sys, "platform", "darwin")
    calls = _fake_pyttsx3(monkeypatch, fail_drivers=("nsss",))
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech("hello there")) is True
    assert calls["init_driver"] == "nsspeech"
    assert calls["said"] == ["hello there"]


def test_speak_nsspeech_off_darwin_is_false(monkeypatch):
    """Off darwin the rung is dead — SAPI owns Windows, Linux has
    no system voice — and pyttsx3 is never even initialised."""
    monkeypatch.setattr(sys, "platform", "win32")
    calls = _fake_pyttsx3(monkeypatch)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech("hello")) is False
    assert calls["init_driver"] is None


def test_speak_nsspeech_missing_pyttsx3_is_false(monkeypatch):
    """No pyttsx3 on darwin: the rung is missing, not an error."""
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setitem(sys.modules, "pyttsx3", None)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech("hello")) is False


def test_speak_nsspeech_engine_failure_is_false(monkeypatch):
    """An NSSpeech engine that throws mid-speech is a missing
    rung — the reply still goes out as text, never an exception."""
    monkeypatch.setattr(sys, "platform", "darwin")
    _fake_pyttsx3(monkeypatch, fail_run=True)
    mixin = LocalLiveSessionVoicesMixin()
    assert asyncio.run(mixin._speak_nsspeech("hello")) is False


# -- Metal-named llama fallback ----------------------------------------

@pytest.mark.parametrize(
    "platform, engine",
    [("darwin", "Metal offload"), ("win32", "GPU offload"),
     ("linux", "GPU offload")],
)
def test_gpu_offload_failure_line_names_metal_on_darwin(platform, engine):
    """A failed n_gpu_layers=-1 on macOS says Metal, not the
    generic GPU — elsewhere the old line is byte-identical."""
    line = gpu_offload_failure_line(RuntimeError("boom"), platform)
    assert line == f"[LocalBrain] {engine} unavailable (boom) — CPU mode"


# -- Mic-denied helpers --------------------------------------------------

def test_mic_denied_hint_darwin_names_exact_path(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    hint = mic_denied_hint()
    assert hint is not None
    assert "System Settings" in hint
    assert "Privacy & Security" in hint
    assert "Microphone" in hint
    assert "VYUK" in hint


@pytest.mark.parametrize("platform", ["win32", "linux"])
def test_mic_denied_hint_off_darwin_is_none(monkeypatch, platform):
    """Off macOS there is no Mac sentence — callers keep their
    existing wording, so Windows text is byte-identical."""
    monkeypatch.setattr(sys, "platform", platform)
    assert mic_denied_hint() is None


@pytest.mark.parametrize(
    "error, expected",
    [
        ("PortAudioError: Permission denied", True),
        ("[Errno 13] Permission denied", True),
        ("The operation is not permitted", True),
        ("Not authorised to use the microphone", True),
        ("not authorized", True),
        ("Microphone access is restricted", True),
        ("Device unavailable", False),
        ("No such device", False),
        ("", False),
        (None, False),
        (OSError("permission denied"), True),
    ],
)
def test_mic_error_is_permission_denial(error, expected):
    assert mic_error_is_permission_denial(error) is expected


# -- Verification-pending sign-in ----------------------------------------

@pytest.mark.parametrize(
    "error_text",
    [
        "access_denied",
        "Error 403: access_denied",
        "This app hasn't completed the Google verification process.",
        "This app isn't verified",
        "This app is not verified",
        "unverified app",
    ],
)
def test_auth_detail_names_verification_pending(error_text):
    """A Testing-mode refusal is NAMED — the same state on macOS
    and Windows, never a Mac-specific error — not just quoted."""
    detail = _auth_detail(Exception(error_text))
    assert error_text in detail
    assert "waiting for Google verification" in detail
    assert "only test accounts can sign in right now" in detail


@pytest.mark.parametrize(
    "error_text",
    [
        "invalid_client: The OAuth client was deleted.",
        "invalid_grant: Token has been expired or revoked.",
        "redirect_uri_mismatch",
    ],
)
def test_auth_detail_other_errors_pass_through(error_text):
    """Any other auth error passes through verbatim — no
    verification sentence is bolted onto a different cause."""
    assert _auth_detail(Exception(error_text)) == error_text


# -- Bundled assets: darwin frozen layout -------------------------------

def _freeze_darwin(monkeypatch, exe_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "executable", str(exe_path))
    monkeypatch.delenv("NOVA_ASSETS_DIR", raising=False)


def test_bundled_assets_dir_darwin_resources_layout(monkeypatch, tmp_path):
    """A frozen .app whose assets sit in Contents/Resources/assets
    resolves there (exe is at Contents/MacOS/vyuk)."""
    app = tmp_path / "VYUK.app" / "Contents"
    (app / "MacOS").mkdir(parents=True)
    (app / "Resources" / "assets").mkdir(parents=True)
    _freeze_darwin(monkeypatch, app / "MacOS" / "vyuk")
    assert local_assets_model.bundled_assets_dir() == app / "Resources" / "assets"


def test_bundled_assets_dir_darwin_internal_layout(monkeypatch, tmp_path):
    """A frozen .app whose assets sit in Contents/MacOS/_internal/
    assets resolves there too (the PyInstaller onedir layout)."""
    app = tmp_path / "VYUK.app" / "Contents"
    (app / "MacOS" / "_internal" / "assets").mkdir(parents=True)
    _freeze_darwin(monkeypatch, app / "MacOS" / "vyuk")
    assert local_assets_model.bundled_assets_dir() == app / "MacOS" / "_internal" / "assets"


def test_bundled_assets_dir_darwin_prefers_exe_dir_assets(monkeypatch, tmp_path):
    """When BOTH layouts exist, <exe_dir>/assets wins (the
    Windows-style relayout a Mac build may use too)."""
    app = tmp_path / "VYUK.app" / "Contents"
    (app / "MacOS" / "assets").mkdir(parents=True)
    (app / "Resources" / "assets").mkdir(parents=True)
    _freeze_darwin(monkeypatch, app / "MacOS" / "vyuk")
    assert local_assets_model.bundled_assets_dir() == app / "MacOS" / "assets"


def test_bundled_assets_dir_win32_frozen_unchanged(monkeypatch, tmp_path):
    """Windows frozen behaviour is untouched: <exe_dir>/assets
    when present, else the package-root fall-through — here the
    worktree's own assets/ (the fall-through still works, exactly
    as before the darwin candidates were added)."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "vyuk.exe"))
    monkeypatch.delenv("NOVA_ASSETS_DIR", raising=False)
    assert (local_assets_model.bundled_assets_dir()
            == Path(__file__).resolve().parents[1] / "assets")


# -- Tesseract path resolution -------------------------------------------

def _no_bundled(monkeypatch):
    """Force 'no bundled assets' for the resolution tests."""
    monkeypatch.setattr(
        local_assets_model, "bundled_assets_dir", lambda: None)


def _make_tesseract(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexec tesseract \"$@\"\n")
    path.chmod(0o755)
    return path


def test_tesseract_path_homebrew_darwin(monkeypatch, tmp_path):
    """On darwin a Homebrew tesseract is found even though a
    Finder-launched GUI app never inherits shell PATH."""
    monkeypatch.setattr(sys, "platform", "darwin")
    _no_bundled(monkeypatch)
    monkeypatch.setattr(local_assets_tesseract, "DATA_DIR", tmp_path / "data")
    brew = _make_tesseract(tmp_path / "brew" / "bin" / "tesseract")
    monkeypatch.setattr(
        local_assets_tesseract, "_darwin_homebrew_prefixes",
        lambda: (tmp_path / "brew",))
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    assert local_assets_tesseract.tesseract_path() == brew


def test_tesseract_path_homebrew_intel_prefix(monkeypatch, tmp_path):
    """Both Homebrew prefixes are consulted — Apple Silicon
    first, Intel second."""
    monkeypatch.setattr(sys, "platform", "darwin")
    _no_bundled(monkeypatch)
    monkeypatch.setattr(local_assets_tesseract, "DATA_DIR", tmp_path / "data")
    intel = _make_tesseract(tmp_path / "usr-local" / "bin" / "tesseract")
    monkeypatch.setattr(
        local_assets_tesseract, "_darwin_homebrew_prefixes",
        lambda: (tmp_path / "opt-homebrew", tmp_path / "usr-local"))
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    assert local_assets_tesseract.tesseract_path() == intel


def test_tesseract_path_skips_non_executable(monkeypatch, tmp_path):
    """A bundled copy that lost its exec bit never shadows a
    working Homebrew copy further down the list."""
    monkeypatch.setattr(sys, "platform", "darwin")
    assets = tmp_path / "assets"
    ocr = assets / "ocr"
    ocr.mkdir(parents=True)
    dead = ocr / "tesseract"
    dead.write_text("not executable")
    dead.chmod(0o644)
    monkeypatch.setattr(
        local_assets_model, "bundled_assets_dir", lambda: assets)
    monkeypatch.setattr(local_assets_tesseract, "DATA_DIR", tmp_path / "data")
    brew = _make_tesseract(tmp_path / "brew" / "bin" / "tesseract")
    monkeypatch.setattr(
        local_assets_tesseract, "_darwin_homebrew_prefixes",
        lambda: (tmp_path / "brew",))
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    assert local_assets_tesseract.tesseract_path() == brew


def test_tesseract_path_none_when_no_engine(monkeypatch, tmp_path):
    """No bundled, data, Homebrew or PATH binary: None — not an
    error; OCR returns None and the caller runs text-only."""
    monkeypatch.setattr(sys, "platform", "darwin")
    _no_bundled(monkeypatch)
    monkeypatch.setattr(local_assets_tesseract, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(
        local_assets_tesseract, "_darwin_homebrew_prefixes", lambda: ())
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    assert local_assets_tesseract.tesseract_path() is None


def test_tesseract_path_bundled_still_wins(monkeypatch, tmp_path):
    """The bundled binary still wins over Homebrew and PATH —
    OCR only ever reads the version the installer shipped."""
    monkeypatch.setattr(sys, "platform", "darwin")
    assets = tmp_path / "assets"
    bundled = _make_tesseract(assets / "ocr" / "tesseract")
    monkeypatch.setattr(
        local_assets_model, "bundled_assets_dir", lambda: assets)
    monkeypatch.setattr(local_assets_tesseract, "DATA_DIR", tmp_path / "data")
    _make_tesseract(tmp_path / "brew" / "bin" / "tesseract")
    monkeypatch.setattr(
        local_assets_tesseract, "_darwin_homebrew_prefixes",
        lambda: (tmp_path / "brew",))
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    assert local_assets_tesseract.tesseract_path() == bundled


# -- Desktop tools refuse honestly under darwin --------------------------

@pytest.fixture
def darwin_backend(monkeypatch):
    """Pretend to be the Mac backend for one test, then restore
    the cached backend (tests must not leak the platform)."""
    from core.platform import get_backend, reset_backend_cache

    monkeypatch.setenv("VYUK_PLATFORM", "darwin")
    reset_backend_cache()
    backend = get_backend()
    assert type(backend).__name__ == "MacBackend"
    yield backend
    reset_backend_cache()


def test_desktop_input_refuses_honestly(darwin_backend):
    from core.desktop import control_input

    for call in (
            lambda: control_input.type_text("hello"),
            lambda: control_input.press_hotkey(["ctrl", "c"]),
            lambda: control_input.mouse_control("click"),
    ):
        result = call()
        assert isinstance(result, str)
        assert "isn't available on this macOS system yet" in result
        assert "nothing was sent" in result


def test_desktop_window_and_a11y_refuse_honestly(darwin_backend):
    from core.desktop import control_window, uia_discover

    window = control_window.window_control("list")
    assert isinstance(window, str)
    assert "isn't available on this macOS system yet" in window
    assert "no windows were touched" in window

    tree = uia_discover.uia_read_tree()
    assert isinstance(tree, str)
    assert "isn't available on this system yet" in tree
    assert "no controls were read" in tree


def test_desktop_capture_refuses_honestly(darwin_backend):
    """Mac Phase 2: the grab returns (False, None) — a denied
    Screen Recording grant must never ship a wallpaper frame —
    so capture_screen raises the honest sentence and
    take_screenshot phrases it, never a claim of success."""
    from core.desktop import control_system
    from core.platform.macos import MacBackend

    assert MacBackend()._os_grab() == (False, None)
    with pytest.raises(RuntimeError, match="isn't available"):
        darwin_backend.capture_screen()
    shot = control_system.take_screenshot()
    assert isinstance(shot, str)
    assert shot.startswith("Could not capture a screenshot:")
    assert "isn't available" in shot


def test_capture_guard_mic_refusal_names_mac_path(monkeypatch):
    """The guard's mic refusal on darwin names the exact
    Settings path; on Windows the wording is byte-identical
    to before."""
    from core import capture_guard
    from core import permission_grants as pg

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(pg, "get_state", lambda kind: "denied")
    monkeypatch.setattr(pg, "permission_never_decided",
                        lambda kind: False)
    ok, message = capture_guard.ensure_capture_allowed("microphone")
    assert ok is False
    assert "System Settings" in message
    assert "Privacy & Security" in message
    assert "Microphone" in message
    assert "VYUK" in message


def test_capture_guard_mic_refusal_windows_unchanged(monkeypatch):
    from core import capture_guard
    from core import permission_grants as pg

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(pg, "get_state", lambda kind: "denied")
    monkeypatch.setattr(pg, "permission_never_decided",
                        lambda kind: False)
    ok, message = capture_guard.ensure_capture_allowed("microphone")
    assert ok is False
    assert message == (
        "Microphone is switched off in Settings, so nothing "
        "was captured. To use it again, switch microphone "
        "back on in Settings.")
