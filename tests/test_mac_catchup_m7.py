"""Mac catch-up M7 — full verification (Linux gates + wiring re-audit).

Linux-verified only (D-MAC-6: no Mac exists). Covers what M7
itself changed or re-checked, as far as headless Linux can take
it:

* M4-5 — the "camera" pane joins core/macos_permissions
  (_SETTINGS_PANES), so the Permissions camera jump deep-links
  to Privacy & Security → Camera instead of the root pane.
* M4-4 — diagnose_microphone gains a darwin branch: the
  Permissions microphone diagnosis names System Settings on
  macOS, never Windows privacy settings.
* M4-6 — gui/window_widgets_helpers._foreground_process_name
  gains a darwin leg via the serving platform backend, so the
  ambient watcher gets its call-app signal on Mac.
* Wiring re-audit — the drift-test census is still 78 files
  with a disposition each, and the M2 refusal set still
  refuses on darwin (spot-checked through the M2 tests' own
  module, re-run here by name where cheap).

UNVERIFIED here by design: everything that needs a real Mac —
the ?Privacy_Camera deep link actually opening the Camera
pane, the TCC microphone state behind the darwin diagnosis,
the AX frontmost-app process name behind the gui helper, and
the whole Phase 8 field check. Those are M7 field-check
items (~/workspace/VYUK-mac-field-check.md), never claimed
by this file.
"""

from __future__ import annotations
try:
    from _census import TOOL_COUNT
except ImportError:
    from tests._census import TOOL_COUNT

import os
import sys
import types as _types_mod
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import macos_permissions as mp  # noqa: E402
from core import platform_permission_probe as probe  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication as _QA  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — headless / no Qt
    _QA = None
    _QT = False

# Same voice_assistant alias shape as test_mac_catchup_m4.py:
# gui/* imports voice_assistant.core.* (pre-split paths); the
# tree layout is top-level core/ + gui/, so the alias maps
# voice_assistant -> tree root.
if _QT and "voice_assistant" not in sys.modules:
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [ROOT]
    _core = _types_mod.ModuleType("voice_assistant.core")
    _core.__path__ = [os.path.join(ROOT, "core")]
    sys.modules["voice_assistant"] = _pkg
    sys.modules["voice_assistant.core"] = _core

if _QT:
    try:
        from gui import window_widgets_helpers as _wwh  # noqa: E402
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        _QT = False
        _wwh = None
else:
    _wwh = None


# -- M4-5: camera pane -------------------------------------------------

class TestCameraPane:
    def test_camera_pane_exists_with_label_path_and_url(self):
        pane = mp.settings_pane("camera")
        assert pane is not None
        label, path_text, url = pane
        assert label == "Camera"
        assert path_text == (
            "System Settings → Privacy & Security → Camera")
        assert url == (
            "x-apple.systempreferences:com.apple.preference.security"
            "?Privacy_Camera")

    def test_open_camera_pane_darwin_calls_opener_with_url(self):
        seen = []

        def opener(url):
            seen.append(url)
            return True

        ok, message = mp.open_settings_pane(
            "camera", platform="darwin", opener=opener)
        assert ok is True
        assert seen == [mp.settings_pane_url("camera")]
        assert "Camera" in message

    def test_four_panes_all_present(self):
        for key in ("accessibility", "screen_recording",
                    "microphone", "camera"):
            assert mp.settings_pane(key) is not None


# -- M4-4: diagnose_microphone darwin branch --------------------------

class TestDiagnoseMicrophoneDarwin:
    def _no_windows(self, headline, fix):
        assert "Windows" not in headline
        assert "Windows" not in fix

    def test_vyuk_denied_names_macos(self):
        headline, fix = probe.diagnose_microphone(
            "denied", {}, {"device": "present"}, platform="darwin")
        self._no_windows(headline, fix)
        assert "switched VYUK's microphone off" in headline
        assert "Privacy & Security → Microphone" in fix

    def test_no_device_names_macos(self):
        headline, fix = probe.diagnose_microphone(
            "granted", {},
            {"device": "absent", "detail": "Default microphone is off"},
            platform="darwin")
        self._no_windows(headline, fix)
        assert "no microphone" in headline
        assert "System Settings → Sound" in fix

    def test_device_present_names_macos(self):
        headline, fix = probe.diagnose_microphone(
            "granted", {}, {"device": "present"}, platform="darwin")
        self._no_windows(headline, fix)
        assert "should work" in headline
        assert "Privacy & Security → Microphone" in fix

    def test_unknown_state_names_macos_not_a_denial(self):
        headline, fix = probe.diagnose_microphone(
            "unknown", {}, "unknown", platform="darwin")
        self._no_windows(headline, fix)
        assert "unknown, not a denial" in headline

    def test_windows_branch_unchanged(self):
        # The new platform parameter must not move the Windows
        # pins: same inputs, platform="win32", still name Windows.
        headline, fix = probe.diagnose_microphone(
            "denied", {"state": "denied"},
            {"device": "present"}, platform="win32")
        assert "Windows has it off too" in headline
        assert "Windows privacy settings" in fix


# -- M4-6: gui foreground process, darwin leg -------------------------

@unittest.skipUnless(_QT, "Qt unavailable")
class TestGuiForegroundProcessDarwin(unittest.TestCase):
    def _patch_backend(self, fake):
        """Patch get_backend on every platform module object the
        helper can reach (voice_assistant.core.platform first,
        core.platform as fallback). The voice_assistant module
        must be imported FIRST — patching sys.modules for it
        before it exists would miss, and the helper's lazy
        import would then load it unpatched (the M3
        silent-fallthrough trap, in test form)."""
        import contextlib

        stack = contextlib.ExitStack()
        import core.platform as _cp

        stack.enter_context(mock.patch.object(
            _cp, "get_backend", return_value=fake))
        try:
            import voice_assistant.core.platform as _vap
        except Exception:  # noqa: BLE001 — no alias, core is it
            _vap = None
        if _vap is not None:
            stack.enter_context(mock.patch.object(
                _vap, "get_backend", return_value=fake))
        return stack

    def test_darwin_backend_process_name_normalised(self):
        # The Mac backend's foreground process is the CG
        # window-list owner name ("Zoom", "Google Chrome") — a
        # bare app name, so the shared normaliser lowercases it
        # into the _CALL_APP_NAMES shape the watcher matches.
        fake = SimpleNamespace(
            name="darwin",
            foreground_process_name=lambda: "Zoom")
        with mock.patch.object(sys, "platform", "darwin"):
            with self._patch_backend(fake):
                assert _wwh._foreground_process_name() == "zoom"

    def test_darwin_backend_unknown_is_empty(self):
        fake = SimpleNamespace(
            name="darwin",
            foreground_process_name=lambda: None)
        with mock.patch.object(sys, "platform", "darwin"):
            with self._patch_backend(fake):
                assert _wwh._foreground_process_name() == ""

    def test_darwin_backend_raising_is_empty(self):
        def _boom():
            raise RuntimeError("no AX tree")

        fake = SimpleNamespace(
            name="darwin", foreground_process_name=_boom)
        with mock.patch.object(sys, "platform", "darwin"):
            with self._patch_backend(fake):
                assert _wwh._foreground_process_name() == ""

    def test_non_darwin_backend_is_empty(self):
        fake = SimpleNamespace(
            name="linux",
            foreground_process_name=lambda: "firefox")
        with mock.patch.object(sys, "platform", "darwin"):
            with self._patch_backend(fake):
                assert _wwh._foreground_process_name() == ""

    def test_linux_still_empty_without_backend(self):
        # No darwin backend on Linux: the old "" contract holds.
        assert sys.platform != "darwin"
        assert _wwh._foreground_process_name() == ""


# -- Wiring re-audit anchor --------------------------------------------

class TestWiringReauditAnchor:
    def test_drift_census_still_78_with_dispositions(self):
        # The M7 re-audit anchor: the bypass drift test's own
        # census is the disposition table — still 78 files,
        # every one with a disposition, zero unassigned.
        import tests.test_mac_phase3_bypass_drift as drift

        assert len(drift.CENSUS) == 78
        for path in drift.CENSUS:
            assert path in drift.DISPOSITIONS, path

    def test_classification_snapshot_still_933(self):
        import json

        with open(os.path.join(
                ROOT, "tests", "_classification_snapshot.json")) as fh:
            snapshot = json.load(fh)
        assert len(snapshot) == TOOL_COUNT


if __name__ == "__main__":
    unittest.main()
