"""Wave 4d voice-path proofs (wiring-fix plan §3, rows W-59–W-66).

Every voice test drives the real funnel (tools.execute), the way a
voice command does: no handler is called directly, no injectable is
passed at the funnel boundary. The only fakes are the seams the
production code already owns (the CoreAudio framework, the osascript
volume helpers, the platform backend, the ``open``/``pgrep`` calls,
the wine prefix) — the voice path itself is real, including the
confirm gate: a gated tool with no approval runs nothing.

Row map:
  W-59  volume steps / mute on macOS (adjust_volume — CoreAudio
        master volume, 5% per step, read back)
  W-60  microphone mute on macOS (set_microphone_mute — the
        mic_control osascript leg, mute is input volume 0)
  W-61  move a window on macOS (monitor_control move_window —
        Accessibility position set via MacNative, verified by
        read-back; the API choice is recorded in the code)
  W-62  winget on macOS (winget_install — owner decision D-62:
        VYUK does not manage Mac packages; the spoken refusal
        names the recorded phrase)
  W-63  Tesseract Intel slice (workflow lipo merge + the Group A
        gate requiring both slices on macOS)
  W-64  host-launcher Mach-O binary (build script + CI step
        wiring verified on Linux; the binary itself still needs
        a Mac runner)
  W-65  launch an application on macOS (launch_application —
        /Applications bundle, then ``open -a``, then PATH)
  W-66  Windows host-launcher relay hang (close_to stdin-close;
        static shape + MinGW compile + a Wine run proving a child
        that reads stdin to EOF exits instead of hanging)

No Mac exists (U-MAC-1), so every darwin behaviour here is proved
against faked seams only — sys.platform patched to "darwin" per
test (monkeypatch-style, reverted after each test; never a
module-level patch), a fake CoreAudio module, fake osascript
helpers, fake pyobjc frameworks. The Mac field check stays open
on every gate entry: a fake proves the wiring shape, never the
live call.
"""

import os
import shutil
import struct
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import core.confirm_gate as confirm_gate
from core.funnel.tools_registry import tools

ROOT = Path(__file__).resolve().parent.parent


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result")


def _refused(name, args, approve=False):
    """A funnel call whose honest answer is a refusal: the
    handler's sentence opens with a refusal opener ("Couldn't",
    "Could not", ...), so the funnel maps it to status
    'refused' (core/funnel/tool_result.py REFUSAL_OPENERS) —
    the message still carries the answer. Returns the message."""
    payload = _call(name, args, approve=approve)
    assert payload.get("status") == "refused", payload
    return payload.get("message")


def setUpModule():  # noqa: N802 -- unittest module hook
    """Mic + camera granted on a TEMPORARY grants store, the
    gate's pattern (tests/test_voice_wiring_gate.py setUpModule):
    set_microphone_mute is microphone-gated, so without the
    grant the funnel refuses before the handler runs. The real
    store is never touched."""
    import tempfile as _tempfile

    from core import permission_grants as _grants

    globals()["_wave4d_tmp"] = _tempfile.TemporaryDirectory()
    tmp = Path(globals()["_wave4d_tmp"].name)
    _grants.set_path_override(tmp / "permission_grants.json")
    for pid in ("microphone", "camera"):
        _grants.set_permission_state(pid, "granted", via="settings")


def tearDownModule():  # noqa: N802 -- unittest module hook
    from core import permission_grants as _grants

    _grants.clear_path_override()
    globals()["_wave4d_tmp"].cleanup()


class _Darwin(unittest.TestCase):
    """sys.platform == "darwin" for one test, reverted after."""

    def setUp(self):
        super().setUp()
        self._platform_patch = mock.patch.object(
            sys, "platform", "darwin")
        self._platform_patch.start()
        self.addCleanup(self._platform_patch.stop)


# ----------------------------------------------------------------------
# Fake CoreAudio (pyobjc shape — copied from
# tests/test_mac_phase6_volume.py, the same call shape the real
# binding documents; see core/platform/_macos_audio.py)
# ----------------------------------------------------------------------

class _FakeCoreAudio(types.ModuleType):
    kAudioObjectSystemObject = 0
    kAudioHardwarePropertyDefaultOutputDevice = 1
    kAudioObjectPropertyScopeGlobal = 2
    kAudioObjectPropertyScopeOutput = 3
    kAudioObjectPropertyElementMaster = 0
    kAudioDevicePropertyVolumeScalar = 4
    kAudioDevicePropertyMute = 5

    def __init__(self, volume=0.5, muted=False):
        super().__init__("CoreAudio")
        self.volume = volume
        self.muted = muted
        self.device_id = 7
        self.channel_volumes = {1: volume, 2: volume}
        self.channel_mutes = {1: muted, 2: muted}

    def AudioObjectPropertyAddress(self, selector, scope, element):
        return (selector, scope, element)

    def _get_result(self, payload: bytes):
        return (0, len(payload), payload)

    def AudioObjectGetPropertyData(self, obj_id, address, qsize, qdata,
                                   size, out):
        selector, _scope, element = address
        if selector == self.kAudioHardwarePropertyDefaultOutputDevice:
            return self._get_result(struct.pack("I", self.device_id))
        if selector == self.kAudioDevicePropertyVolumeScalar:
            value = (self.volume if element == 0
                     else self.channel_volumes.get(element, self.volume))
            return self._get_result(struct.pack("f", value))
        if selector == self.kAudioDevicePropertyMute:
            value = (self.muted if element == 0
                     else self.channel_mutes.get(element, self.muted))
            return self._get_result(struct.pack("I", 1 if value else 0))
        return (9999, size, b"")

    def AudioObjectSetPropertyData(self, obj_id, address, qsize, qdata,
                                   size, payload):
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
        return (0, True)


def _darwin_coreaudio(testcase, fake):
    """Install the fake CoreAudio module for one test."""
    patcher = mock.patch.dict(sys.modules, {"CoreAudio": fake})
    patcher.start()
    testcase.addCleanup(patcher.stop)
    return fake


# ----------------------------------------------------------------------
# W-59 — volume steps / mute on macOS
# ----------------------------------------------------------------------

class AdjustVolumeMacTests(_Darwin):
    def test_w59_volume_down_by_voice(self):
        fake = _darwin_coreaudio(self, _FakeCoreAudio(volume=0.5))
        out = _result(_call("adjust_volume",
                            {"action": "down", "steps": 3}, approve=True))
        self.assertEqual(
            out, "Decreased volume by 3 steps. "
                 "The volume is now at 35%.")
        self.assertAlmostEqual(fake.volume, 0.35, places=2)

    def test_w59_volume_up_by_voice(self):
        fake = _darwin_coreaudio(self, _FakeCoreAudio(volume=0.5))
        out = _result(_call("adjust_volume",
                            {"action": "up", "steps": 2}, approve=True))
        self.assertEqual(
            out, "Increased volume by 2 steps. "
                 "The volume is now at 60%.")
        self.assertAlmostEqual(fake.volume, 0.60, places=2)

    def test_w59_volume_clamps_at_zero(self):
        fake = _darwin_coreaudio(self, _FakeCoreAudio(volume=0.05))
        out = _result(_call("adjust_volume",
                            {"action": "down", "steps": 10}, approve=True))
        self.assertIn("The volume is now at 0%.", out)
        self.assertAlmostEqual(fake.volume, 0.0, places=2)

    def test_w59_mute_toggles_by_voice(self):
        fake = _darwin_coreaudio(self, _FakeCoreAudio(volume=0.5,
                                                      muted=False))
        out = _result(_call("adjust_volume", {"action": "mute"},
                            approve=True))
        self.assertEqual(
            out, "Toggled master audio mute. "
                 "The volume is now at 50% (MUTED).")
        self.assertTrue(fake.muted)
        out = _result(_call("adjust_volume", {"action": "mute"},
                            approve=True))
        self.assertIn("(live (unmuted)).", out)
        self.assertFalse(fake.muted)

    def test_w59_unknown_action(self):
        # The schema enum refuses 'sideways' before the handler
        # runs — the handler's own "Unknown volume action" line
        # is unreachable through the funnel, and the validation
        # refusal is the honest answer here.
        payload = _call("adjust_volume", {"action": "sideways"},
                        approve=True)
        self.assertEqual(payload.get("status"), "refused")
        self.assertEqual(payload.get("kind"), "validation")
        self.assertIn("must be one of ['up', 'down', 'mute']",
                      payload.get("message", ""))

    def test_w59_no_coreaudio_is_honest(self):
        # darwin with NO CoreAudio module at all (pyobjc missing):
        # the volume cannot be read, so nothing is claimed changed.
        # The sentence opens with "Couldn't", so the funnel maps
        # it to status 'refused' (REFUSAL_OPENERS) — the message
        # still carries the answer.
        patcher = mock.patch.dict(sys.modules, {})
        patcher.start()
        self.addCleanup(patcher.stop)
        sys.modules.pop("CoreAudio", None)
        out = _refused("adjust_volume",
                       {"action": "down", "steps": 3}, approve=True)
        self.assertIn("Couldn't read the volume", out)
        self.assertIn("CoreAudio", out)


# ----------------------------------------------------------------------
# W-60 — microphone mute on macOS
# ----------------------------------------------------------------------

class _FakeOsascriptVolume:
    """osascript volume settings as mutable state."""

    def __init__(self, input_volume=70):
        self.input_volume = input_volume
        self.output_volume = 50
        self.output_muted = False
        self.set_calls = []

    def settings(self):
        return {"input_volume": self.input_volume,
                "output_volume": self.output_volume,
                "output_muted": self.output_muted}

    def set_input(self, level):
        self.set_calls.append(level)
        self.input_volume = int(level)
        return True


class MicMuteMacTests(_Darwin):
    def setUp(self):
        super().setUp()
        import core.skills_system_tuning as tuning

        self._tuning = tuning
        self._fake = _FakeOsascriptVolume(input_volume=70)
        self._p1 = mock.patch.object(
            tuning, "osascript_volume_settings",
            self._fake.settings)
        self._p2 = mock.patch.object(
            tuning, "osascript_set_input_volume",
            self._fake.set_input)
        self._p1.start()
        self._p2.start()
        self.addCleanup(self._p1.stop)
        self.addCleanup(self._p2.stop)
        self._old_level = tuning._MAC_LAST_INPUT_LEVEL
        tuning._MAC_LAST_INPUT_LEVEL = None
        self.addCleanup(
            setattr, tuning, "_MAC_LAST_INPUT_LEVEL", self._old_level)

    def test_w60_mute_by_voice(self):
        out = _result(_call("set_microphone_mute", {"state": "mute"},
                            approve=True))
        self.assertEqual(
            out, "Microphone muted (confirmed). Input level is 0%.")
        self.assertEqual(self._fake.input_volume, 0)

    def test_w60_unmute_restores_level(self):
        _result(_call("set_microphone_mute", {"state": "mute"},
                      approve=True))
        out = _result(_call("set_microphone_mute", {"state": "off"},
                            approve=True))
        self.assertEqual(
            out, "Microphone unmuted — it's live now (confirmed). "
                 "Input level is 70%.")
        self.assertEqual(self._fake.input_volume, 70)

    def test_w60_toggle_by_voice(self):
        out = _result(_call("set_microphone_mute", {"state": "toggle"},
                            approve=True))
        self.assertEqual(
            out, "Microphone muted (confirmed). Input level is 0%.")

    def test_w60_osascript_silent_is_honest(self):
        self._p1.stop()
        with mock.patch.object(
                self._tuning, "osascript_volume_settings",
                return_value=None):
            # Opens with "Couldn't" -> the funnel maps it to
            # status 'refused'; the message still carries it.
            out = _refused("set_microphone_mute",
                           {"state": "mute"}, approve=True)
        self.assertIn("Couldn't read the microphone's state", out)
        self.assertIn("osascript didn't answer", out)


# ----------------------------------------------------------------------
# W-61 — move a window on macOS (fake pyobjc frameworks, the
# tests/test_mac_phase3_windows.py shape)
# ----------------------------------------------------------------------

def _cg_window(number, title, pid=100, owner="Google Chrome",
               bounds=(100, 200, 800, 600)):
    return {
        "kCGWindowNumber": number,
        "kCGWindowOwnerPID": pid,
        "kCGWindowOwnerName": owner,
        "kCGWindowBounds": {"X": bounds[0], "Y": bounds[1],
                            "Width": bounds[2], "Height": bounds[3]},
        "kCGWindowLayer": 0,
        "kCGWindowIsOnscreen": True,
        "kCGWindowName": title,
    }


class _FakeAXElement:
    def __init__(self, attrs=None):
        self.attrs = dict(attrs or {})


class _FakeAppServices61:
    def __init__(self, *, trusted=True, app_elements=None,
                 fail_position_set=False):
        self.trusted = trusted
        self.app_elements = dict(app_elements or {})
        self.fail_position_set = fail_position_set
        self.calls = []
        self.kAXFocusedWindowAttribute = "AXFocusedWindow"
        self.kAXWindowsAttribute = "AXWindows"
        self.kAXTitleAttribute = "AXTitle"
        self.kAXPositionAttribute = "AXPosition"
        self.kAXSizeAttribute = "AXSize"
        self.kAXMinimizedAttribute = "AXMinimized"
        self.kAXCloseButtonAttribute = "AXCloseButton"
        self.kAXRaiseAction = "AXRaise"
        self.kAXPressAction = "AXPress"

    def AXIsProcessTrusted(self):
        return self.trusted

    def AXUIElementCreateApplication(self, pid):
        return self.app_elements.get(int(pid))

    def AXUIElementCopyAttributeValue(self, element, attr):
        self.calls.append(("copy", attr))
        if element is None or attr not in element.attrs:
            return (2, None)
        return (0, element.attrs[attr])

    def AXUIElementSetAttributeValue(self, element, attr, value):
        self.calls.append(("set", attr, value))
        if self.fail_position_set and attr == "AXPosition":
            return 1
        element.attrs[attr] = value
        return 0

    def AXUIElementPerformAction(self, element, action):
        self.calls.append(("perform", action))
        return 0


class _FakeQuartz61:
    def __init__(self, *, main_bounds=(0, 0, 1440, 900), windows=None):
        self.main_bounds = main_bounds
        self.windows = list(windows or [])
        self.kCGWindowListOptionOnScreenOnly = 1
        self.kCGNullWindowID = 0
        self.kCGWindowImageDefault = 0
        self.CGPreflightScreenCaptureAccess = lambda: True

    def CGMainDisplayID(self):
        return 1

    def CGDisplayBounds(self, display_id):
        return self.main_bounds

    def CGDisplayPixelsWide(self, display_id):
        return int(self.main_bounds[2])

    def CGDisplayPixelsHigh(self, display_id):
        return int(self.main_bounds[3])

    def CGWindowListCopyWindowInfo(self, option, window_id):
        return list(self.windows)


class _FakeScreen61:
    def __init__(self, bounds, scale=1.0):
        self._bounds = bounds
        self._scale = scale

    def frame(self):
        return self._bounds

    def backingScaleFactor(self):
        return self._scale


class _FakeNSScreen61:
    def __init__(self, screens, main):
        self._screens = screens
        self._main = main

    def screens(self):
        return list(self._screens)

    def mainScreen(self):
        return self._main


class _FakeAppKit61:
    def __init__(self, screens, main):
        self.NSScreen = _FakeNSScreen61(screens, main)


def _fake_frameworks61(*, trusted=True, fail_position_set=False):
    """Two 1440x900 / 1920x900 displays side by side (scale 1.0),
    Chrome 800x600 at top-left (100, 100) pixels on display 1,
    Terminal on display 1 too."""
    from core.platform._macos_native import MacNative

    main = _FakeScreen61((0, 0, 1440, 900))
    second = _FakeScreen61((1440, 0, 1920, 900))
    chrome_win = _FakeAXElement({
        "AXTitle": "Google Chrome",
        "AXPosition": (100, 800),  # top-left pixel (100, 100)
        "AXSize": (800, 600),
        "AXMinimized": False,
    })
    chrome_app = _FakeAXElement({"AXWindows": [chrome_win]})
    terminal_win = _FakeAXElement({
        "AXTitle": "Terminal",
        "AXPosition": (1200, 800),
        "AXSize": (700, 500),
        "AXMinimized": False,
    })
    terminal_app = _FakeAXElement({"AXWindows": [terminal_win]})
    quartz = _FakeQuartz61(windows=[
        _cg_window(100, "Google Chrome", pid=100),
        _cg_window(101, "Terminal", pid=101, owner="Terminal",
                   bounds=(1200, 100, 700, 500)),
    ])
    appkit = _FakeAppKit61([main, second], main)
    services = _FakeAppServices61(
        trusted=trusted,
        app_elements={100: chrome_app, 101: terminal_app},
        fail_position_set=fail_position_set)
    native = MacNative(frameworks=types.SimpleNamespace(
        Quartz=quartz, AppKit=appkit, ApplicationServices=services))
    return native, services, chrome_win


class MacMoveNativeTests(unittest.TestCase):
    def test_w61_move_to_second_display(self):
        native, _services, chrome_win = _fake_frameworks61()
        out = native.move_window_to_display("Chrome", 2)
        self.assertEqual(
            out, "Moved 'Google Chrome' to monitor 2 (1920×900) — "
                 "confirmed by reading its position back.")
        # Target top-left pixels (1480, 40) -> Quartz points
        # (1480, 860) on the 900-high main display.
        self.assertEqual(chrome_win.attrs["AXPosition"], (1480, 860))

    def test_w61_move_windows_dispatcher_routes(self):
        native, _services, chrome_win = _fake_frameworks61()
        handled, out = native.windows("move_window", "Chrome", 2)
        self.assertTrue(handled)
        self.assertIn("Moved 'Google Chrome' to monitor 2", out)
        self.assertEqual(chrome_win.attrs["AXPosition"], (1480, 860))

    def test_w61_no_such_window(self):
        native, _services, _win = _fake_frameworks61()
        out = native.move_window_to_display("Nope", 2)
        self.assertEqual(
            out, "No window found with title containing 'Nope'.")

    def test_w61_ambiguous_refuses_and_moves_nothing(self):
        native, services, chrome_win = _fake_frameworks61()
        # A second window with "Chrome" in its title.
        services.app_elements[102] = _FakeAXElement({"AXWindows": [
            _FakeAXElement({"AXTitle": "Chrome DevTools",
                            "AXPosition": (0, 0), "AXSize": (100, 100)})]})
        native._quartz().windows.append(
            _cg_window(102, "Chrome DevTools", pid=102,
                       owner="Google Chrome", bounds=(0, 0, 100, 100)))
        out = native.move_window_to_display("Chrome", 2)
        self.assertIn("matches 2 windows", out)
        self.assertIn("Say the exact title", out)
        self.assertNotIn(("set", "AXPosition", (1480, 860)),
                         services.calls)
        self.assertEqual(chrome_win.attrs["AXPosition"], (100, 800))

    def test_w61_bad_monitor_index(self):
        native, _services, _win = _fake_frameworks61()
        out = native.move_window_to_display("Chrome", 5)
        self.assertEqual(
            out, "There is no monitor 5 — this Mac has 2 monitor(s). "
                 "Use monitor_control 'list' to see them.")

    def test_w61_untrusted_is_undeliverable(self):
        native, _services, _win = _fake_frameworks61(trusted=False)
        out = native.move_window_to_display("Chrome", 2)
        self.assertIn("Accessibility", out)

    def test_w61_position_set_failure_moves_nothing(self):
        native, _services, chrome_win = _fake_frameworks61(
            fail_position_set=True)
        out = native.move_window_to_display("Chrome", 2)
        self.assertIn("Could not move 'Google Chrome'", out)
        self.assertIn("Accessibility reported an error", out)
        self.assertEqual(chrome_win.attrs["AXPosition"], (100, 800))

    def test_w61_no_displays_is_honest(self):
        native, _services, _win = _fake_frameworks61()
        native._frameworks.AppKit = None
        # AppKit gone: _display_bounds_points falls back to the
        # main display only via Quartz — so force the empty case
        # by removing Quartz bounds instead.
        native._frameworks.AppKit = _FakeAppKit61([], None)
        native._frameworks.Quartz.main_bounds = None
        out = native.move_window_to_display("Chrome", 2)
        self.assertIn("display list could not be read", out)


class MonitorControlMacVoiceTests(_Darwin):
    def test_w61_move_window_by_voice(self):
        from core.platform._macos_native import MacNative
        from core.platform.macos import MacBackend

        native, _services, chrome_win = _fake_frameworks61()
        backend = MacBackend()
        backend._mac_native = native
        with mock.patch("core.platform.get_backend",
                        return_value=backend):
            out = _result(_call(
                "monitor_control",
                {"action": "move_window", "title_substring": "Chrome",
                 "monitor_index": 2}, approve=True))
        self.assertEqual(
            out, "Moved 'Google Chrome' to monitor 2 (1920×900) — "
                 "confirmed by reading its position back.")
        self.assertEqual(chrome_win.attrs["AXPosition"], (1480, 860))

    def test_w61_move_without_backend_is_honest(self):
        with mock.patch("core.platform.get_backend",
                        side_effect=RuntimeError("no backend")):
            out = _result(_call(
                "monitor_control",
                {"action": "move_window", "title_substring": "Chrome",
                 "monitor_index": 2}, approve=True))
        self.assertIn("Moving a window to another display", out)
        self.assertIn("could not be reached", out)


# ----------------------------------------------------------------------
# W-62 — winget on macOS (owner decision D-62)
# ----------------------------------------------------------------------

class WingetMacDecisionTests(_Darwin):
    def test_w62_install_refuses_naming_the_decision(self):
        out = _result(_call("winget_install",
                            {"query": "Google Chrome", "confirm": True},
                            approve=True))
        self.assertIn("VYUK does not manage Mac packages", out)
        self.assertIn("winget is the Windows package manager", out)

    def test_w62_engine_prose_names_the_decision(self):
        from core.skills_system_apps_startup import (
            _engine_unavailable_prose)

        out = _engine_unavailable_prose(
            "engine_unavailable: winget is the Windows package "
            "manager — this system is not Windows", "")
        self.assertIn("VYUK does not manage Mac packages", out)


# ----------------------------------------------------------------------
# W-63 — Tesseract Intel slice (workflow lipo merge + gate)
# ----------------------------------------------------------------------

def _workflow_text():
    return (ROOT / ".github" / "workflows" / "build-mac-dmg.yml"
            ).read_text(encoding="utf-8")


def _stage_mac_pack_for_gate(root: Path):
    """A minimal staged Mac pack the Group A gate passes on Linux:
    Whisper over its floor, a fat-magic Tesseract, tessdata."""
    whisper = root / "whisper"
    whisper.mkdir(parents=True)
    (whisper / "model.bin").write_bytes(b"\0" * 11_000_000)
    for name in ("config.json", "preprocessor_config.json",
                 "tokenizer.json", "vocabulary.txt"):
        (whisper / name).write_text("{}\n", encoding="utf-8")
    ocr = root / "ocr"
    tessdata = ocr / "tessdata"
    tessdata.mkdir(parents=True)
    tess = ocr / "tesseract"
    tess.write_bytes(bytes.fromhex("CAFEBABE") + b"\0" * 100)
    tess.chmod(0o755)
    (tessdata / "eng.traineddata").write_bytes(b"fake-eng")
    (tessdata / "hin.traineddata").write_bytes(b"fake-hin")


class TesseractIntelTests(unittest.TestCase):
    def test_w63_intel_slice_from_conda_forge(self):
        text = _workflow_text()
        # No Intel Homebrew bottle exists for 5.5.5 (formula
        # API, arm64 macOS bottles only) and the separate
        # Intel-runner job is a paid larger runner (macos-15-
        # intel, out under the $0 rule) — the Intel slice
        # comes from conda-forge osx-64 via micromamba.
        self.assertIn("micromamba", text)
        self.assertIn("--platform=osx-64", text)
        self.assertIn("conda-forge", text)
        self.assertIn("tesseract=5.5.5", text)
        self.assertNotIn("macos-15-intel", text)
        self.assertNotIn("build-intel-tesseract", text)
        self.assertNotIn("brew install --build-from-source tesseract",
                         text)

    def test_w63_merge_step_lipos_both_slices(self):
        text = _workflow_text()
        self.assertIn("lipo -create", text)
        self.assertIn("x86_64", text)
        # The merge lives in the Tesseract staging step, before
        # the Group A gate, or the gate would pass a thin binary.
        self.assertLess(
            text.index("lipo -create"),
            text.index("check_mac_pack.py --require --verify-sha"))
        # The step fails loudly when either slice is missing.
        self.assertIn("has no arm64 slice", text)
        self.assertIn("has no x86_64 slice", text)

    def test_w63_gate_requires_both_slices_on_darwin(self):
        import installer.check_mac_pack as gate

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "assets"
            _stage_mac_pack_for_gate(root)
            # Linux: no lipo to ask — the magic check is the gate.
            ok, lines, _total = gate.check_mac_pack(root)
            self.assertTrue(ok, lines)
            with mock.patch.object(sys, "platform", "darwin"):
                with mock.patch.object(
                        gate, "_lipo_archs",
                        return_value=["arm64"]):
                    ok, lines, _total = gate.check_mac_pack(root)
                    self.assertFalse(ok)
                    self.assertTrue(any("not universal2" in line
                                        for line in lines))
                with mock.patch.object(
                        gate, "_lipo_archs",
                        return_value=["arm64", "x86_64"]):
                    ok, lines, _total = gate.check_mac_pack(root)
                    self.assertTrue(ok, lines)
                    self.assertTrue(any(
                        "universal2 (arm64 + x86_64)" in line
                        for line in lines))

    def test_w63_lipo_archs_helper(self):
        import installer.check_mac_pack as gate

        with mock.patch("shutil.which", return_value=None):
            self.assertIsNone(gate._lipo_archs(Path("x")))
        fake = types.SimpleNamespace(
            returncode=0, stdout="arm64 x86_64\n", stderr="")
        with mock.patch("shutil.which", return_value="/usr/bin/lipo"), \
                mock.patch("subprocess.run", return_value=fake):
            self.assertEqual(gate._lipo_archs(Path("x")),
                             ["arm64", "x86_64"])


# ----------------------------------------------------------------------
# W-64 — host-launcher Mach-O binary (build script + CI wiring)
# ----------------------------------------------------------------------

class HostLauncherMacTests(unittest.TestCase):
    def test_w64_build_script_refuses_off_mac(self):
        proc = subprocess.run(
            ["bash", "installer/build_host_launcher_mac.sh"],
            capture_output=True, text=True, timeout=30, cwd=ROOT)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("macOS", proc.stderr)
        self.assertFalse(
            (ROOT / "browser_extension" / "host_launcher").exists(),
            "no binary must be produced off macOS")

    def test_w64_ci_builds_launcher_before_freeze(self):
        text = _workflow_text()
        self.assertIn("bash installer/build_host_launcher_mac.sh", text)
        self.assertLess(
            text.index("bash installer/build_host_launcher_mac.sh"),
            text.index("pyinstaller --noconfirm --clean "
                       "installer/vyuk-mac.spec"))

    def test_w64_script_names_the_real_manifest_candidates(self):
        # Wave 4d fix: the script's --install-into comment used to
        # name Contents/Resources/browser_extension as the FIRST
        # frozen candidate; darwin_launcher_path tries
        # Frameworks/_internal first.
        text = (ROOT / "installer" / "build_host_launcher_mac.sh"
                ).read_text(encoding="utf-8")
        self.assertIn("Contents/Frameworks/_internal/browser_extension",
                      text)
        self.assertIn("clang -O2 -arch arm64 -arch x86_64", text)


# ----------------------------------------------------------------------
# W-65 — launch an application on macOS
# ----------------------------------------------------------------------

class LaunchAppMacTests(_Darwin):
    def setUp(self):
        super().setUp()
        from core.funnel import tools_handlers_capture_launch as launch_mod

        self._launch_mod = launch_mod
        self._real_run = subprocess.run
        self.open_calls = []
        self.pgrep_calls = []
        self.pgrep_ok = True
        self.open_rc = 0
        self.open_stderr = ""

        def _fake_run(cmd, **kw):
            if isinstance(cmd, list) and cmd and cmd[0] == "open":
                self.open_calls.append(list(cmd))
                return types.SimpleNamespace(
                    returncode=self.open_rc, stdout="",
                    stderr=self.open_stderr)
            if isinstance(cmd, list) and cmd and cmd[0] == "pgrep":
                self.pgrep_calls.append(list(cmd))
                return types.SimpleNamespace(
                    returncode=0 if self.pgrep_ok else 1,
                    stdout="1234\n" if self.pgrep_ok else "",
                    stderr="")
            return self._real_run(cmd, **kw)

        self._run_patch = mock.patch.object(
            launch_mod.subprocess, "run", _fake_run)
        self._run_patch.start()
        self.addCleanup(self._run_patch.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.app_dir = Path(self._tmp.name) / "Applications"
        self.app_dir.mkdir()
        self._dirs_patch = mock.patch.object(
            launch_mod.ToolHandlersCaptureLaunchMixin, "_mac_app_dirs",
            return_value=[self.app_dir])
        self._dirs_patch.start()
        self.addCleanup(self._dirs_patch.stop)

    def test_w65_open_chrome_bundle_by_voice(self):
        (self.app_dir / "Google Chrome.app").mkdir()
        out = _result(_call("launch_application",
                            {"app_name": "chrome"}, approve=True))
        self.assertEqual(out, "Opened chrome.")
        self.assertEqual(self.open_calls, [
            ["open", str(self.app_dir / "Google Chrome.app")]])
        self.assertEqual(self.pgrep_calls,
                         [["pgrep", "-x", "Google Chrome"]])

    def test_w65_open_by_name_when_no_bundle(self):
        out = _result(_call("launch_application",
                            {"app_name": "chrome"}, approve=True))
        self.assertEqual(out, "Opened chrome.")
        self.assertEqual(self.open_calls,
                         [["open", "-a", "Google Chrome"]])

    def test_w65_arguments_reach_the_app(self):
        out = _result(_call(
            "launch_application",
            {"app_name": "chrome", "arguments": "--new-window"},
            approve=True))
        self.assertEqual(out, "Opened chrome.")
        self.assertEqual(self.open_calls, [[
            "open", "-a", "Google Chrome", "--args", "--new-window"]])

    def test_w65_unknown_app_is_honest(self):
        self.open_rc = 1
        self.open_stderr = ("Unable to find application named "
                            "'nope'.")
        with mock.patch.object(self._launch_mod.shutil, "which",
                               return_value=None):
            # Opens with "Could not" -> the funnel maps it to
            # status 'refused'; the message still carries it.
            out = _refused("launch_application",
                           {"app_name": "nope"}, approve=True)
        self.assertEqual(
            out, "Could not find an application named 'nope' on this "
                 "Mac — nothing was launched. Check the name, or "
                 "give the full path to the program.")

    def test_w65_unconfirmed_launch_is_honest(self):
        self.pgrep_ok = False
        out = _result(_call("launch_application",
                            {"app_name": "chrome"}, approve=True))
        self.assertEqual(
            out, "Opened chrome. It was launched, but no process "
                 "could be confirmed yet — it may still be loading.")

    def test_w65_path_fallback_runs_a_command(self):
        self.open_rc = 1
        self.open_stderr = "Unable to find application."
        tool = Path(self._tmp.name) / "mytool"
        tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        tool.chmod(0o755)
        with mock.patch.object(self._launch_mod.shutil, "which",
                               return_value=str(tool)), \
                mock.patch.object(self._launch_mod.subprocess, "Popen",
                                  return_value=mock.MagicMock()):
            out = _result(_call("launch_application",
                                {"app_name": "mytool"}, approve=True))
        self.assertEqual(out, "Launched mytool successfully.")


# ----------------------------------------------------------------------
# W-66 — Windows host-launcher relay hang (close_to stdin-close)
# ----------------------------------------------------------------------

def _launcher_c_text():
    return (ROOT / "browser_extension" / "host_launcher.c"
            ).read_text(encoding="utf-8")


class WindowsRelayTests(unittest.TestCase):
    def test_w66_relay_closes_stdin_write_end(self):
        text = _launcher_c_text()
        # RelayArgs carries the close flag (the Mac twin's shape).
        self.assertIn("BOOL close_to;", text)
        # The relay thread closes `to` when the direction ends.
        self.assertIn("if (args->close_to", text)
        self.assertIn("CloseHandle(args->to);", text)
        # Exactly one side closes: the single-owner claim.
        self.assertIn("InterlockedExchange(&args->closed_to, 1)",
                      text)
        # The stdin direction closes; the stdout direction must not.
        self.assertIn("child_stdin_write, TRUE, 0", text)
        self.assertIn("GetStdHandle(STD_OUTPUT_HANDLE), FALSE, 0", text)

    def test_w66_wmain_never_double_closes_stdin(self):
        text = _launcher_c_text()
        # child_stdin_write is closed in exactly one place, inside
        # the single-owner claim — never unconditionally in wmain
        # (the relay thread may already have closed it).
        self.assertEqual(text.count("CloseHandle(child_stdin_write);"),
                         1)
        self.assertIn(
            "if (InterlockedExchange(&to_child.closed_to, 1) == 0) {",
            text)

    def test_w66_cross_compiles_clean(self):
        mingw = shutil.which("x86_64-w64-mingw32-gcc")
        if mingw is None:
            self.skipTest("MinGW cross-compiler not installed")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "host_launcher.exe"
            proc = subprocess.run(
                [mingw, "-O2", "-municode", "-Wall", "-Wextra",
                 "-o", str(out), "host_launcher.c"],
                capture_output=True, text=True, timeout=120,
                cwd=ROOT / "browser_extension")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stderr, "",
                             "the relay change must compile warning-free")
            self.assertTrue(out.is_file())
            self.assertGreater(out.stat().st_size, 0)

    def test_w66_child_reading_stdin_to_eof_exits(self):
        """End to end under Wine: a child that reads stdin to EOF
        exits, and the launcher returns its exit code, instead of
        waiting on the child forever (the pre-fix hang). Skipped
        without MinGW + Wine; the wine prefix is ~500 MB, so it
        lives under tmp_path only when that disk has room, else
        under $HOME (a small tmpfs /tmp cannot hold it)."""
        mingw = shutil.which("x86_64-w64-mingw32-gcc")
        wine = (shutil.which("wine64") or shutil.which("wine")
                or ("/usr/lib/wine/wine64"
                    if Path("/usr/lib/wine/wine64").exists() else None))
        if mingw is None or wine is None:
            self.skipTest("MinGW + Wine are needed for the relay run")
        tmp_base = Path(tempfile.gettempdir())
        try:
            free = shutil.disk_usage(tmp_base).free
        except OSError:
            free = 0
        if free < 1_500_000_000:
            base = Path.home()
        else:
            base = tmp_base
        with tempfile.TemporaryDirectory(prefix="wine4d-",
                                         dir=str(base)) as tmp:
            tmp = Path(tmp)
            root = tmp / "install"
            launcher_dir = root / "browser_extension"
            launcher_dir.mkdir(parents=True)
            (tmp / "fake_host.c").write_text(
                "#include <windows.h>\n"
                "int wmain(void) {\n"
                "    char buf[4096]; DWORD got = 0;\n"
                "    HANDLE in = GetStdHandle(STD_INPUT_HANDLE);\n"
                "    for (;;) {\n"
                "        if (!ReadFile(in, buf, sizeof(buf), &got, NULL)"
                " || got == 0) { break; }\n"
                "    }\n"
                "    return 0;\n"
                "}\n", encoding="utf-8")
            launcher = launcher_dir / "host_launcher.exe"
            fake_host = tmp / "fake_host.exe"
            for src, dst in (
                    (ROOT / "browser_extension" / "host_launcher.c",
                     launcher),
                    ((tmp / "fake_host.c"), fake_host)):
                proc = subprocess.run(
                    [mingw, "-O2", "-municode", "-o", str(dst), str(src)],
                    capture_output=True, text=True, timeout=120)
                self.assertEqual(proc.returncode, 0, proc.stderr)
            env = dict(os.environ, WINEDEBUG="-all",
                       WINEPREFIX=str(tmp / "prefix"))
            proc = subprocess.run(
                [wine, "wineboot", "--init"],
                capture_output=True, text=True, timeout=180, env=env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            (tmp / "prefix" / "drive_c").mkdir(
                parents=True, exist_ok=True)
            shutil.copy2(fake_host,
                         tmp / "prefix" / "drive_c" / "fake_host.exe")
            proc = subprocess.run(
                [wine, "reg", "add",
                 r"HKCU\Software\VYUK\BrowserHost",
                 "/v", "PythonPath", "/t", "REG_SZ",
                 "/d", r"C:\fake_host.exe", "/f"],
                capture_output=True, text=True, timeout=120, env=env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            msg = b'{"v": 1, "kind": "ping"}'
            data = struct.pack("<I", len(msg)) + msg
            try:
                proc = subprocess.run(
                    [wine, str(launcher), "chrome-extension://x/",
                     "--parent-window=1"],
                    input=data, capture_output=True, timeout=90, env=env)
            except subprocess.TimeoutExpired:
                self.fail("the launcher hung after stdin closed — "
                          "the child never saw EOF (W-66 not fixed)")
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(proc.stdout, b"")


if __name__ == "__main__":
    unittest.main()
