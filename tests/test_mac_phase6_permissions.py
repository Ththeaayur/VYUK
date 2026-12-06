"""Mac Phase 6 (Group C) — TCC permission onboarding + autostart +
companion firewall.

Tests for the first-use permission flow in core/macos_permissions.py
(each grant requested once, at first use, with a plain-words
explanation and a deep link; a denial remembered in DATA_DIR, never
re-prompted in a session; a mid-session revocation degrades at the
next call), the launchd autostart in core/presence.py, the
--minimized launch, and the companion firewall prompt in
core/companion.py.

Linux-tested only (platform="darwin" via the seams + faked HOME /
data dir) — the live Mac parts stay UNVERIFIED (D-MAC-6): the TCC
prompts appearing once, Login Items autostart, the firewall prompt.
"""

import json
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import companion as comp  # noqa: E402
from core import macos_permissions as mp  # noqa: E402
from core import presence  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_session_prompts():
    # The backend cache is reset too: several tests patch
    # sys.platform to darwin, and get_backend() caches the
    # MacBackend the moment anything asks for it (the companion
    # start consults the capture guard, which resolves the
    # backend) — restoring sys.platform alone would not drop
    # it, and a leaked MacBackend on Linux starves the fake
    # ImageGrab in desktopreach's GrabScope tests (the same leak
    # Phase 1's GUI tests document). Production never changes
    # sys.platform, so this is test isolation only.
    _reset_backend_cache()
    mp.reset_session_prompts()
    yield
    mp.reset_session_prompts()
    _reset_backend_cache()


def _reset_backend_cache():
    try:
        from core.platform import reset_backend_cache

        reset_backend_cache()
    except Exception:  # noqa: BLE001 — cache reset is best-effort
        pass


def _denied_requester():
    """A fake system prompt the user answers with Deny."""
    calls = []

    def requester():
        calls.append(True)
        return False, "not granted after the prompt"

    requester.calls = calls
    return requester


def _granted_requester():
    """A fake system prompt the user answers with Allow."""
    calls = []

    def requester():
        calls.append(True)
        return True, "granted"

    requester.calls = calls
    return requester


def _unshowable_requester():
    """A prompt that cannot be shown at all (no framework/pyobjc)."""
    calls = []

    def requester():
        calls.append(True)
        return None, "could not be shown"

    requester.calls = calls
    return requester


# -- Settings panes -------------------------------------------------

class TestSettingsPanes:
    def test_all_four_panes_have_url_and_path(self):
        for key in ("accessibility", "screen_recording",
                    "microphone", "camera"):
            pane = mp.settings_pane(key)
            assert pane is not None
            label, path_text, url = pane
            assert label
            assert path_text.startswith(
                "System Settings → Privacy & Security →")
            assert url.startswith("x-apple.systempreferences:")
            assert mp.settings_pane_url(key) == url

    def test_camera_pane_is_the_camera_deep_link(self):
        # Mac catch-up M7 (M4-5): the camera pane deep-links to
        # Privacy & Security → Camera, the same scheme as the
        # other three panes — the Permissions camera jump no
        # longer falls back to the root pane.
        assert mp.settings_pane_url("camera") == (
            "x-apple.systempreferences:com.apple.preference.security"
            "?Privacy_Camera")

    def test_unknown_permission_has_no_pane(self):
        assert mp.settings_pane("location") is None
        assert mp.settings_pane_url("location") is None

    def test_open_pane_off_macos_refuses(self):
        ok, message = mp.open_settings_pane(
            "microphone", platform="linux")
        assert ok is False
        assert "only on macOS" in message

    def test_open_pane_darwin_calls_opener_once_with_url(self):
        seen = []

        def opener(url):
            seen.append(url)
            return True

        ok, message = mp.open_settings_pane(
            "accessibility", platform="darwin", opener=opener)
        assert ok is True
        assert seen == [mp.settings_pane_url("accessibility")]
        assert "Accessibility" in message

    def test_open_pane_opener_failure_is_a_refusal(self):
        def opener(url):
            raise RuntimeError("no open command")

        ok, message = mp.open_settings_pane(
            "screen_recording", platform="darwin", opener=opener)
        assert ok is False
        assert "Screen Recording" in message
        assert "by hand" in message

    def test_open_pane_unknown_key_refuses(self):
        ok, _message = mp.open_settings_pane(
            "location", platform="darwin", opener=lambda url: True)
        assert ok is False


# -- Plain-words explanations ---------------------------------------

class TestExplanations:
    def test_explain_names_why_and_pane(self):
        text = mp.explain_permission(
            "accessibility", "click and type on the desktop by voice")
        assert "Accessibility" in text
        assert "click and type on the desktop by voice" in text
        assert "System Settings → Privacy & Security → Accessibility" in text
        assert "Allow" in text

    def test_denied_names_pane_and_no_reprompt_promise(self):
        text = mp.denied_explanation(
            "microphone", "hear your spoken commands")
        assert "Microphone" in text
        assert "System Settings → Privacy & Security → Microphone" in text
        assert "will not ask again" in text


# -- Denial record --------------------------------------------------

class TestDenialRecord:
    def test_record_and_load_round_trip(self, tmp_path):
        entry = mp.record_denial(
            "screen_recording", "read the screen", data_dir=tmp_path)
        assert entry["count"] == 1
        assert entry["feature"] == "read the screen"
        assert entry["denied_at"]
        loaded = mp.load_denials(data_dir=tmp_path)
        assert loaded["screen_recording"]["count"] == 1
        record_path = tmp_path / "mac_permission_denials.json"
        assert record_path.is_file()
        assert json.loads(record_path.read_text())["screen_recording"]

    def test_record_increments_count(self, tmp_path):
        mp.record_denial("microphone", data_dir=tmp_path)
        entry = mp.record_denial("microphone", data_dir=tmp_path)
        assert entry["count"] == 2

    def test_corrupt_record_reads_as_empty(self, tmp_path):
        (tmp_path / "mac_permission_denials.json").write_text(
            "{not json", encoding="utf-8")
        assert mp.load_denials(data_dir=tmp_path) == {}

    def test_clear_denial_forgets(self, tmp_path):
        mp.record_denial("accessibility", data_dir=tmp_path)
        mp.clear_denial("accessibility", data_dir=tmp_path)
        assert mp.load_denials(data_dir=tmp_path) == {}

    def test_unknown_key_is_not_recorded(self, tmp_path):
        assert mp.record_denial("camera", data_dir=tmp_path) == {}
        assert mp.load_denials(data_dir=tmp_path) == {}


# -- The first-use gate ---------------------------------------------

class TestEnsurePermission:
    def test_off_macos_is_a_noop(self, tmp_path):
        req = _denied_requester()
        ok, _message = mp.ensure_permission(
            "microphone", "hear", platform="linux",
            probe={"microphone": "denied"}, data_dir=tmp_path,
            requester=req)
        assert ok is True
        assert req.calls == []

    def test_unknown_key_refuses(self, tmp_path):
        ok, message = mp.ensure_permission(
            "camera", platform="darwin", data_dir=tmp_path)
        assert ok is False
        assert "unknown" in message

    def test_granted_proceeds_and_clears_a_stale_denial(self, tmp_path):
        mp.record_denial("accessibility", data_dir=tmp_path)
        req = _denied_requester()
        ok, _message = mp.ensure_permission(
            "accessibility", "click", platform="darwin",
            probe={"accessibility": "granted"}, data_dir=tmp_path,
            requester=req)
        assert ok is True
        assert req.calls == []
        assert mp.load_denials(data_dir=tmp_path) == {}

    def test_remembered_denial_refuses_without_prompting(self, tmp_path):
        mp.record_denial("screen_recording", "read the screen",
                         data_dir=tmp_path)
        req = _denied_requester()
        ok, message = mp.ensure_permission(
            "screen_recording", "read the screen", platform="darwin",
            probe={"screen_recording": "denied"}, data_dir=tmp_path,
            requester=req)
        assert ok is False
        assert req.calls == []
        assert "Screen Recording" in message
        assert "will not ask again" in message

    def test_first_use_prompts_once_then_grants(self, tmp_path):
        req = _granted_requester()
        probe = {"accessibility": "denied"}

        def _probe(key):
            return probe[key]

        ok, _message = mp.ensure_permission(
            "accessibility", "click", platform="darwin",
            probe=_probe, data_dir=tmp_path, requester=req)
        # The fake requester says Allow, but the probe still says
        # denied — the re-probe is authoritative, so the denial is
        # recorded and the call refuses. (The probe is the test's
        # stand-in for the live state; a real Allow flips it.)
        assert ok is False
        assert len(req.calls) == 1
        assert mp.load_denials(data_dir=tmp_path)["accessibility"]["count"] == 1
        # Second call in the same session: no second prompt, the
        # remembered denial refuses.
        ok2, _message2 = mp.ensure_permission(
            "accessibility", "click", platform="darwin",
            probe=_probe, data_dir=tmp_path, requester=req)
        assert ok2 is False
        assert len(req.calls) == 1

    def test_first_use_grant_when_probe_flips(self, tmp_path):
        req = _granted_requester()
        state = {"accessibility": "denied"}

        def _probe(key):
            return state[key]

        def _flipping_requester():
            state["accessibility"] = "granted"
            return req()

        ok, _message = mp.ensure_permission(
            "accessibility", "click", platform="darwin",
            probe=_probe, data_dir=tmp_path,
            requester=_flipping_requester)
        assert ok is True
        assert mp.load_denials(data_dir=tmp_path) == {}

    def test_unshowable_prompt_falls_through(self, tmp_path):
        # The prompt machinery cannot ask (no framework/pyobjc):
        # the gate lets the call through — the feature's own
        # probe is the backstop — and does not re-prompt.
        req = _unshowable_requester()
        ok, _message = mp.ensure_permission(
            "screen_recording", "read the screen", platform="darwin",
            probe={"screen_recording": "unknown"}, data_dir=tmp_path,
            requester=req)
        assert ok is True
        assert len(req.calls) == 1
        ok2, _message2 = mp.ensure_permission(
            "screen_recording", "read the screen", platform="darwin",
            probe={"screen_recording": "unknown"}, data_dir=tmp_path,
            requester=req)
        assert ok2 is True
        assert len(req.calls) == 1

    def test_revocation_mid_session_degrades_at_next_call(self, tmp_path):
        req = _denied_requester()
        state = {"microphone": "granted"}

        def _probe(key):
            return state[key]

        ok, _message = mp.ensure_permission(
            "microphone", "hear", platform="darwin",
            probe=_probe, data_dir=tmp_path, requester=req)
        assert ok is True
        # The user revokes the grant in Settings mid-session.
        state["microphone"] = "denied"
        ok2, message2 = mp.ensure_permission(
            "microphone", "hear", platform="darwin",
            probe=_probe, data_dir=tmp_path, requester=req)
        assert ok2 is False
        assert "Microphone" in message2
        assert len(req.calls) == 1
        # And the denial is now remembered.
        assert "microphone" in mp.load_denials(data_dir=tmp_path)

    def test_microphone_not_determined_prompts_once(self, tmp_path):
        req = _granted_requester()
        state = {"microphone": "unknown"}

        def _probe(key):
            return state[key]

        def _flipping_requester():
            state["microphone"] = "granted"
            return req()

        ok, _message = mp.ensure_permission(
            "microphone", "hear", platform="darwin",
            probe=_probe, data_dir=tmp_path,
            requester=_flipping_requester)
        assert ok is True
        assert len(req.calls) == 1


class TestRequestPermission:
    def test_second_direct_ask_in_one_session_refuses(self, tmp_path):
        req = _unshowable_requester()
        ok, _message = mp.request_permission(
            "microphone", platform="darwin", data_dir=tmp_path,
            requester=req, probe={"microphone": "unknown"})
        assert ok is True  # unshowable: fall through
        ok2, message2 = mp.request_permission(
            "microphone", platform="darwin", data_dir=tmp_path,
            requester=req, probe={"microphone": "unknown"})
        assert ok2 is False
        assert "will not ask again" in message2
        assert len(req.calls) == 1

    def test_requester_exception_falls_through(self, tmp_path):
        def _boom():
            raise RuntimeError("prompt exploded")

        ok, _message = mp.ensure_permission(
            "accessibility", "click", platform="darwin",
            probe={"accessibility": "unknown"}, data_dir=tmp_path,
            requester=_boom)
        assert ok is True


class TestRealRequesters:
    def test_requesters_do_not_raise_without_mac_frameworks(self):
        # On this Linux box there are no Mac frameworks and no
        # pyobjc: every requester reports "could not show" (None)
        # instead of raising or faking a denial.
        granted, _detail = mp._request_accessibility_ctypes()
        assert granted is None
        granted, _detail = mp._request_screen_recording_ctypes()
        assert granted is None
        granted, _detail = mp._request_microphone_pyobjc(timeout=0.1)
        assert granted is None


# -- Wiring: vision / clicks / mic ----------------------------------

class TestFirstUseWiring:
    def test_vision_gate_denies_before_capture(self, monkeypatch):
        from core.click_anywhere_tool import capture_grounding_shot

        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(
            "core.capture_guard.foreground_capture_block",
            lambda: None)
        monkeypatch.setattr(
            mp, "ensure_permission",
            lambda key, feature="", **kw: (
                False, "macOS has Screen Recording off for VYUK"))
        called = []
        shot = capture_grounding_shot(
            capture_fn=lambda: called.append(True) or
            (b"jpeg", 10, 10, (0, 0, 10, 10)))
        assert shot == (None, "macOS has Screen Recording off for VYUK")
        assert called == []

    def test_vision_gate_passes_through_when_granted(self, monkeypatch):
        from core.click_anywhere_tool import capture_grounding_shot

        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(
            "core.capture_guard.foreground_capture_block",
            lambda: None)
        monkeypatch.setattr(
            mp, "ensure_permission",
            lambda key, feature="", **kw: (True, ""))
        shot = capture_grounding_shot(
            capture_fn=lambda: (b"jpeg", 10, 10, (0, 0, 10, 10)))
        assert shot == (b"jpeg", 10, 10, (0, 0, 10, 10))

    def test_click_gate_denies_visible_click_on_darwin(
            self, monkeypatch):
        from core.click_anywhere_tool import click_anywhere

        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(
            "core.click_anywhere_tool.resolve_default_route",
            lambda browser="chrome": ("sight", None))
        monkeypatch.setattr(
            mp, "ensure_permission",
            lambda key, feature="", **kw: (
                False, "macOS has Accessibility off for VYUK"))
        out = click_anywhere("click", name="OK")
        assert out["ok"] is False
        assert "Accessibility" in out["reason"]
        assert out["rule"] == "mac-accessibility-denied"

    def test_click_gate_skips_browser_routes(self, monkeypatch):
        from core.click_anywhere_tool import click_anywhere

        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(
            "core.click_anywhere_tool.resolve_route",
            lambda route, browser="chrome": ("extension", None))
        seen = []
        monkeypatch.setattr(
            mp, "ensure_permission",
            lambda key, feature="", **kw: seen.append(key) or (True, ""))
        monkeypatch.setattr(
            "core.click_anywhere_tool._extension_act",
            lambda *a, **kw: {"status": "ok"})
        out = click_anywhere("click", name="OK", route="extension")
        assert out["status"] == "ok"
        assert seen == []

    def test_mic_gate_denies_at_capture_guard(self, monkeypatch):
        from core import capture_guard

        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(
            mp, "ensure_permission",
            lambda key, feature="", **kw: (
                False, "macOS has the microphone off for VYUK"))
        ok, message = capture_guard.ensure_capture_allowed("microphone")
        assert ok is False
        assert "microphone" in message.lower()

    def test_mic_gate_passes_through_when_granted(self, monkeypatch):
        from core import capture_guard

        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(
            mp, "ensure_permission",
            lambda key, feature="", **kw: (True, ""))
        # Falls through to the existing in-app checks: a tuple,
        # no raise, no TCC refusal.
        ok, _message = capture_guard.ensure_capture_allowed("microphone")
        assert isinstance(ok, bool)


# -- Autostart (launchd) --------------------------------------------

class _FakeLaunchctl:
    """A launchctl stand-in: records argv, returns rc 0 unless
    told to fail a form."""

    def __init__(self, fail_forms=()):
        self.calls = []
        self.fail_forms = set(fail_forms)

    def __call__(self, argv):
        self.calls.append(list(argv))
        form = argv[1] if len(argv) > 1 else ""
        return mock.Mock(returncode=1 if form in self.fail_forms else 0,
                         stderr="")


@pytest.fixture()
def darwin(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    return monkeypatch


class TestDarwinAutostart:
    def test_argv_is_source_with_minimized(self, darwin):
        argv = presence.darwin_autostart_argv()
        assert argv[0] == sys.executable
        assert argv[-1] == "--minimized"
        assert argv[1].endswith("main.py")

    def test_argv_is_frozen_binary_with_minimized(self, darwin, monkeypatch):
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        argv = presence.darwin_autostart_argv()
        assert argv == [sys.executable, "--minimized"]

    def test_plist_text(self, darwin):
        text = presence._darwin_plist_text(
            ["/Applications/VYUK.app/Contents/MacOS/vyuk", "--minimized"])
        assert "<string>com.vyuk</string>" in text
        assert "<key>RunAtLoad</key>" in text
        assert "<true/>" in text
        assert "--minimized" in text
        assert "KeepAlive" not in text

    def test_enable_writes_plist_and_loads(self, darwin, tmp_path):
        runner = _FakeLaunchctl()
        message = presence.set_autostart(
            True, home=tmp_path, launchctl_runner=runner)
        plist = (tmp_path / "Library" / "LaunchAgents"
                 / "com.vyuk.plist")
        assert plist.is_file()
        assert presence.autostart_enabled(home=tmp_path) is True
        assert "Auto-start is on" in message
        assert "sign in on this Mac" in message
        assert runner.calls[0][1] == "bootstrap"
        assert str(plist) in runner.calls[0]

    def test_disable_removes_plist_and_unloads(self, darwin, tmp_path):
        runner = _FakeLaunchctl()
        presence.set_autostart(True, home=tmp_path,
                               launchctl_runner=runner)
        runner.calls.clear()
        message = presence.set_autostart(
            False, home=tmp_path, launchctl_runner=runner)
        plist = (tmp_path / "Library" / "LaunchAgents"
                 / "com.vyuk.plist")
        assert not plist.exists()
        assert presence.autostart_enabled(home=tmp_path) is False
        assert "Auto-start is off" in message
        assert runner.calls[0][1] == "bootout"

    def test_enable_with_failed_load_still_counts_for_next_signin(
            self, darwin, tmp_path):
        runner = _FakeLaunchctl(fail_forms=("bootstrap", "load"))
        message = presence.set_autostart(
            True, home=tmp_path, launchctl_runner=runner)
        plist = (tmp_path / "Library" / "LaunchAgents"
                 / "com.vyuk.plist")
        assert plist.is_file()
        assert presence.autostart_enabled(home=tmp_path) is True
        assert "next sign-in" in message

    def test_bootstrap_falls_back_to_load(self, darwin, tmp_path):
        runner = _FakeLaunchctl(fail_forms=("bootstrap",))
        ok, _detail = presence._darwin_launchctl(
            "load", tmp_path / "com.vyuk.plist", runner=runner)
        assert ok is True
        assert [c[1] for c in runner.calls] == ["bootstrap", "load"]

    def test_autostart_command_carries_minimized(self, darwin):
        assert "--minimized" in presence.autostart_command()

    def test_windows_paths_unchanged_off_macos(self):
        # Linux keeps the pre-Phase-6 answers: no autostart here.
        assert presence.autostart_enabled() is None
        assert "Windows feature" in presence.set_autostart(True)
        assert "Windows feature" in presence.set_autostart(False)


# -- Companion firewall ----------------------------------------------

class TestCompanionFirewall:
    def test_prompt_text_names_prompt_and_fix(self):
        text = comp.mac_firewall_prompt_text(platform="darwin")
        assert text is not None
        assert "accept incoming network connections" in text
        assert "Allow" in text
        assert "Deny" in text
        assert "System Settings → Network → Firewall" in text
        assert comp.mac_firewall_prompt_text(platform="linux") is None
        assert comp.mac_firewall_fix_path(platform="darwin") is not None
        assert comp.mac_firewall_fix_path(platform="linux") is None

    def test_first_start_explains_once(self, monkeypatch, tmp_path):
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(comp, "_DATA_DIR", str(tmp_path))
        session = comp._CompanionSession()
        try:
            ok, message = session.start()
            assert ok, message
            assert "accept incoming network connections" in message
            assert "System Settings → Network → Firewall" in message
            marker = tmp_path / "companion_firewall_explained"
            assert marker.is_file()
            assert "firewall_hint" in session.status()
            assert "Firewall" in session.status()["firewall_hint"]
        finally:
            session.stop()
        # Second start: the prompt is explained once, not again.
        session2 = comp._CompanionSession()
        try:
            ok, message = session2.start()
            assert ok, message
            assert "accept incoming network connections" not in message
            assert "firewall_hint" in session2.status()
        finally:
            session2.stop()

    def test_denied_firewall_does_not_crash_or_hang_start(
            self, monkeypatch, tmp_path):
        # A Deny is invisible to the app — the bind still
        # succeeds, the server still runs, the message names the
        # consequence and the fix. That IS the degrade path: no
        # crash, no hang, no silent failure.
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(comp, "_DATA_DIR", str(tmp_path))
        session = comp._CompanionSession()
        try:
            ok, message = session.start()
            assert ok, message
            assert session.is_running()
            assert session.url.startswith("http://")
            assert "If you click Deny" in message
        finally:
            session.stop()

    def test_status_has_no_firewall_hint_off_macos(
            self, monkeypatch, tmp_path):
        monkeypatch.setattr(comp, "_DATA_DIR", str(tmp_path))
        session = comp._CompanionSession()
        try:
            ok, _message = session.start()
            assert ok
            assert "firewall_hint" not in session.status()
        finally:
            session.stop()
