"""Mac catch-up M4 — UI rebuild on Mac (P0–P9 + mini orb visuals).

Linux-verified only (D-MAC-6: no Mac exists). Covers what M4
changed or re-checked, as far as headless Linux can take it:

* F-7 — the Mac first-run guide page rejoins the 4-step
  onboarding order on darwin (between the voice step and the
  first task), with the step chrome reading "Step 3 of 4 —
  Voice" on it, and stays out of the choice-only dialog.
* M4-2 — the Settings Permissions page names macOS, not
  Windows, on darwin (D2 copy, jump buttons, OS state line),
  and the D2 jump opens the System Settings pane through
  core/macos_permissions (the camera jump deep-links since
  M7 added the camera pane — M4-5; the root-pane fallback
  still exists for a seam without the pane).
* Light mode is first-class: resolve_theme(mode="Light") is a
  real Light theme, distinct from Dark.
* M4-1 — the agent overlay stays hidden on darwin (its
  display-affinity gate is Windows-only, and not showing is
  the specified behaviour there — the Mac leg,
  NSWindowSharingNone via a MacNative seam, is M7 work).
* Home renders on darwin: the main window constructs, shows
  and resizes at 1280 and 1920 under VYUK_PLATFORM=darwin.

UNVERIFIED here by design: real Retina rendering, the real
dock icon and menu bar, real fullscreen behaviour, the Mac
guide page and System Settings jumps on a real Mac, and the
Light theme as a human sees it. Those are M7 field-check
items, never claimed by this file.
"""

from __future__ import annotations

import os
import sys
import types as _types_mod
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtGui import QDesktopServices  # noqa: E402
    from PySide6.QtWidgets import QApplication as _QA  # noqa: E402
    from PySide6.QtWidgets import QDialog as _QDialog  # noqa: E402
    from PySide6.QtWidgets import QLabel as _QLabel  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — headless / no Qt
    _QA = None
    _QLabel = None
    QDesktopServices = None
    _QT = False

# The `voice_assistant` package is synthesised, not on disk (the
# test_ui_p2 shape): gui/* imports voice_assistant.core.*
# (pre-split paths); the tree layout is top-level core/ + gui/, so
# the alias maps voice_assistant -> tree root. Set up once at
# import, only when no alias exists yet.
if _QT and "voice_assistant" not in sys.modules:
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [ROOT]
    _core = _types_mod.ModuleType("voice_assistant.core")
    _core.__path__ = [os.path.join(ROOT, "core")]
    sys.modules["voice_assistant"] = _pkg
    sys.modules["voice_assistant.core"] = _core

if _QT:
    try:
        import main  # noqa: F401,E402 — registers voice_assistant
        from gui.onboarding import OnboardingDialog  # noqa: E402
        from gui import pf_permissions as _pf  # noqa: E402
        from gui.agent_overlay import (  # noqa: E402
            OverlayWindow, apply_display_affinity)
        from gui.theme import (  # noqa: E402
            THEME_MODES, detect_system_mode, resolve_theme)
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        _QT = False
        OnboardingDialog = None
        _pf = None
        OverlayWindow = None
        apply_display_affinity = None
        THEME_MODES = ()
        detect_system_mode = None
        resolve_theme = None
else:
    OnboardingDialog = None
    _pf = None
    OverlayWindow = None
    apply_display_affinity = None
    THEME_MODES = ()
    detect_system_mode = None
    resolve_theme = None


def _fake_os_probe(results):
    """A platform_probe callable returning SimpleNamespace
    results (the page reads them through _os_field)."""
    return lambda: dict(results)


def _os_ns(state, reason=""):
    return SimpleNamespace(state=state, reason=reason)


@unittest.skipUnless(_QT, "Qt unavailable")
class MacGuideOnboardingTests(unittest.TestCase):
    """F-7: the Mac first-run guide page in the 3-step order
    (merge #7: installer Phase 4 cut the Done page out of the
    wizard, so the walk is hello → sign-in → voice → Mac guide
    and Next on the guide finishes; the Done moment lives on
    Home now)."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_mac_guide_page_in_darwin_first_run_order(self):
        with mock.patch.object(sys, "platform", "darwin"):
            dlg = self._dialog()
            self.assertIsNotNone(dlg._mac_first_run_page)
            self.assertIn(dlg._mac_first_run_page, dlg._page_order)
            # Merge #7: the old "permissions" stage name is gone
            # with the installer's 3-step cut — the guide is an
            # interstitial inside the voice step now.
            self.assertEqual(
                dlg._stage_of_page(dlg._mac_first_run_page),
                "voice")
            self.assertIn(dlg._mac_first_run_page,
                          dlg._applicable_pages())
            # Merge #7: the browser page is a deleted None
            # sentinel in installer Phase 4, so it can no longer
            # anchor the order — the guide follows the mic page
            # and is last in the walked order instead.
            idx = {w: i for i, w in enumerate(dlg._page_order)}
            self.assertLess(idx[dlg._mic_page],
                            idx[dlg._mac_first_run_page])
            self.assertEqual(idx[dlg._mac_first_run_page],
                             len(dlg._page_order) - 1)
            self.assertEqual(
                dlg._applicable_pages(),
                [dlg._hello_page, dlg._signin_page, dlg._mic_page,
                 dlg._mac_first_run_page])

    def test_mac_guide_page_walked_between_mic_and_finish(self):
        with mock.patch.object(sys, "platform", "darwin"):
            dlg = self._dialog()
            seen = [dlg.pages.currentWidget()]
            dlg.btn_next.click()
            seen.append(dlg.pages.currentWidget())
            dlg.ob_btn_signin_skip.click()
            seen.append(dlg.pages.currentWidget())
            dlg.btn_next.click()
            seen.append(dlg.pages.currentWidget())
            # The guide is an interstitial inside the voice step:
            # the chrome reads "Step 3 of 3 — Voice" on it, and
            # the 3-step count stands (merge #7: installer Phase
            # 4 cut the Done page out of the wizard).
            self.assertIn("Step 3 of 3", dlg._step_label.text())
            self.assertIn("Voice", dlg._step_label.text())
            self.assertEqual(dlg._step_bar.value(), 3)
            self.assertEqual(
                seen,
                [dlg._hello_page, dlg._signin_page, dlg._mic_page,
                 dlg._mac_first_run_page])
            # Back still walks guide → mic, and Next returns.
            dlg.btn_back.click()
            self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)
            dlg.btn_next.click()
            self.assertIs(dlg.pages.currentWidget(),
                          dlg._mac_first_run_page)
            # Next on the guide finishes the wizard (accept) —
            # there is no Done page any more; the Done moment
            # lives on Home.
            dlg.btn_next.click()
            self.assertEqual(dlg.result(),
                             _QDialog.DialogCode.Accepted)

    def test_mac_guide_page_skipped_by_choice_only_on_darwin(self):
        with mock.patch.object(sys, "platform", "darwin"):
            dlg = self._dialog(choice_only=True)
            self.assertNotIn(dlg._mac_first_run_page,
                             dlg._applicable_pages())

    def test_mac_guide_page_absent_off_darwin(self):
        self.assertNotEqual(sys.platform, "darwin")
        dlg = self._dialog()
        self.assertIsNone(dlg._mac_first_run_page)
        # Merge #7: the Done page left the wizard in installer
        # Phase 4 — the order is three steps, no Done, no guide.
        self.assertEqual(
            list(dlg._page_order),
            [dlg._hello_page, dlg._signin_page, dlg._mic_page])


@unittest.skipUnless(_QT, "Qt unavailable")
class PermissionsMacCopyTests(unittest.TestCase):
    """M4-2: the Permissions page names macOS on darwin."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _widget(self, **kwargs):
        widget = _pf.PermissionsWidget(**kwargs)
        self.addCleanup(widget.deleteLater)
        return widget

    def _darwin_widget(self):
        # Warm the lazy imports on Linux first: the widget's
        # construction imports gui_facade modules lazily, and
        # importing new modules while sys.platform is faked is
        # the stdlib _scproxy trap the Phase 1 GUI suite warns
        # about. After this warm-up the darwin build below only
        # reads cached modules. The darwin patch covers the
        # build only; callers patch again around clicks, since
        # the jump handler reads sys.platform at click time.
        warm = self._widget(
            platform_probe=_fake_os_probe({
                "microphone": _os_ns("allowed"),
                "camera": _os_ns("allowed"),
            }),
            device_reader=lambda: {"device": "present"})
        warm.deleteLater()
        with mock.patch.object(sys, "platform", "darwin"):
            return self._widget(
                platform_probe=_fake_os_probe({
                    "microphone": _os_ns("allowed"),
                    "camera": _os_ns("allowed"),
                }),
                device_reader=lambda: {"device": "present"})

    def test_darwin_buttons_and_copy_name_macos(self):
        widget = self._darwin_widget()
        self.assertIn("Open macOS microphone settings",
                      widget._os_settings_buttons["microphone"]
                      .text())
        self.assertIn("Open macOS camera settings",
                      widget._os_settings_buttons["camera"].text())
        labels = [w.text() for w in
                  widget.findChildren(_QLabel)]
        d2 = [t for t in labels if
              "Switching this off stops VYUK using it" in t]
        self.assertEqual(len(d2), 2)
        for text in d2:
            self.assertIn("macOS", text)
            self.assertNotIn("Windows", text)
        shown = " ".join(labels)
        self.assertNotIn("Open Windows", shown)

    def test_darwin_os_state_line_names_macos(self):
        with mock.patch.object(sys, "platform", "darwin"):
            entry = _pf.PermissionEntry(
                "microphone", "Microphone", "used for",
                "unknown", "Settings switch")
            entry.os_state = "unknown"
            self.assertIn("macOS: couldn't be read",
                          entry.os_state_line())
            entry.os_state = "allowed"
            self.assertIn("macOS: on", entry.os_state_line())
            entry.os_state = "denied"
            entry.os_reason = ""
            self.assertIn("macOS: off", entry.os_state_line())

    def test_darwin_mic_jump_uses_macos_pane(self):
        calls = []

        class _FakeMac:
            def settings_pane_url(self, key):
                return ("x-apple.systempreferences:com.apple"
                        ".preference.security?Privacy_Microphone"
                        if key == "microphone" else None)

            def open_settings_pane(self, key):
                calls.append(key)
                return True, "opened"

        widget = self._darwin_widget()
        with mock.patch.object(sys, "platform", "darwin"):
            with mock.patch.object(
                    _pf, "_load_macos_permissions",
                    return_value=_FakeMac()), \
                    mock.patch.object(
                        QDesktopServices, "openUrl") as _opened:
                widget._os_settings_buttons["microphone"].click()
                self.assertEqual(calls, ["microphone"])
                _opened.assert_not_called()

    def test_darwin_camera_jump_uses_macos_pane(self):
        # Mac catch-up M7 (M4-5): the camera pane exists in the
        # seam now, so the camera jump deep-links like the mic
        # jump instead of falling back to the root pane.
        calls = []

        class _FakeMac:
            def settings_pane_url(self, key):
                return ("x-apple.systempreferences:com.apple"
                        ".preference.security?Privacy_Camera"
                        if key == "camera" else None)

            def open_settings_pane(self, key):
                calls.append(key)
                return True, "opened"

        widget = self._darwin_widget()
        with mock.patch.object(sys, "platform", "darwin"):
            with mock.patch.object(
                    _pf, "_load_macos_permissions",
                    return_value=_FakeMac()), \
                    mock.patch.object(
                        QDesktopServices, "openUrl") as _opened:
                widget._os_settings_buttons["camera"].click()
                self.assertEqual(calls, ["camera"])
                _opened.assert_not_called()

    def test_darwin_camera_jump_falls_back_to_root_pane(self):
        # The root-pane fallback still exists for a seam without
        # a camera pane (e.g. an older macos_permissions) — this
        # test pins the fallback path, not the current seam:
        # since M7 the real seam HAS the pane, so the jump above
        # deep-links instead.
        class _FakeMac:
            def settings_pane_url(self, key):
                return None

            def open_settings_pane(self, key):
                raise AssertionError("no pane — must not be called")

        widget = self._darwin_widget()
        with mock.patch.object(sys, "platform", "darwin"):
            with mock.patch.object(
                    _pf, "_load_macos_permissions",
                    return_value=_FakeMac()), \
                    mock.patch.object(
                        QDesktopServices, "openUrl") as _opened:
                widget._os_settings_buttons["camera"].click()
                self.assertEqual(_opened.call_count, 1)
                url = _opened.call_args.args[0]
                self.assertIn("com.apple.preference.security",
                              url.toString())
                self.assertNotIn("ms-settings", url.toString())

    def test_linux_buttons_still_name_windows(self):
        self.assertNotEqual(sys.platform, "darwin")
        widget = self._widget(
            platform_probe=_fake_os_probe({
                "microphone": _os_ns("allowed"),
                "camera": _os_ns("allowed"),
            }),
            device_reader=lambda: {"device": "present"})
        self.assertIn("Open Windows microphone settings",
                      widget._os_settings_buttons["microphone"].text())
        self.assertIn("Open Windows camera settings",
                      widget._os_settings_buttons["camera"].text())


@unittest.skipUnless(_QT, "Qt unavailable")
class ThemeLightTests(unittest.TestCase):
    """Light is first-class: a real Light theme, not Dark renamed."""

    def test_light_mode_is_a_real_theme(self):
        self.assertIn("Light", THEME_MODES)
        dark = resolve_theme(mode="Dark")
        light = resolve_theme(mode="Light")
        self.assertEqual(light.mode, "Light")
        self.assertNotEqual(light.bg, dark.bg)
        # Light surfaces are light; Dark surfaces are dark.
        self.assertGreater(
            sum(int(light.bg[i:i + 2], 16) for i in (1, 3, 5)),
            sum(int(dark.bg[i:i + 2], 16) for i in (1, 3, 5)))

    def test_detect_system_mode_never_raises(self):
        # On this headless Linux cell Qt answers nothing, so the
        # documented degradation is Dark (winreg is Windows-only
        # and the import fails silently into the same answer).
        # The Mac path is Qt styleHints().colorScheme(), which
        # runs first whenever Qt can answer.
        self.assertEqual(detect_system_mode(), "Dark")


@unittest.skipUnless(_QT, "Qt unavailable")
class AgentOverlayMacTests(unittest.TestCase):
    """M4-1: the agent overlay stays hidden on darwin.

    Its display-affinity gate is Windows-only (WDA), and not
    showing is the specified behaviour on a machine that cannot
    exclude the window from capture. The Mac leg
    (NSWindowSharingNone via a MacNative seam) is M7 work, not
    a silent show of a capturable overlay.
    """

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def test_affinity_gate_refuses_on_darwin(self):
        with mock.patch.object(sys, "platform", "darwin"):
            self.assertFalse(apply_display_affinity(12345))

    def test_overlay_window_stays_hidden_on_darwin(self):
        with mock.patch.object(sys, "platform", "darwin"):
            window = OverlayWindow((0, 0, 800, 600), model=None)
            try:
                self.assertFalse(window.show_overlay())
                self.assertFalse(window.shown())
            finally:
                window.close()


@unittest.skipUnless(_QT, "Qt unavailable")
class HomeRendersOnDarwinTests(unittest.TestCase):
    """Home renders on darwin (Linux Qt smoke + headless checks).

    The main window constructs, shows and resizes at 1280 and
    1920 under VYUK_PLATFORM=darwin; the wide-chat Home layout
    (pinned chat splitter, composer dock last) is the same
    layout Windows renders — no darwin-specific geometry.
    """

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def test_main_window_renders_at_1280_and_1920_on_darwin(self):
        old = os.environ.get("VYUK_PLATFORM")
        os.environ["VYUK_PLATFORM"] = "darwin"
        try:
            from core.platform import reset_backend_cache
            reset_backend_cache()
            from PySide6.QtCore import QSettings as _QSettings
            _QSettings("NovaAI", "Nova").setValue("onboarded", True)
            from gui import main_window as mw
            app = _QA.instance() or _QA([])
            window = mw.MainWindow()
            try:
                for timer_name in ("audio_timer",):
                    timer = getattr(window, "audio_timer", None)
                    if timer is not None:
                        timer.stop()
                mini = getattr(window, "mini_orb", None)
                if mini is not None:
                    mini_timer = getattr(mini, "_timer", None)
                    if mini_timer is not None:
                        mini_timer.stop()
                window.show()
                app.processEvents()
                self.assertTrue(window.isVisible())
                self.assertEqual(window.windowTitle(), "VYUK")
                window.resize(1280, 800)
                app.processEvents()
                self.assertEqual(window.size().width(), 1280)
                window.resize(1920, 1080)
                app.processEvents()
                self.assertEqual(window.size().width(), 1920)
                self.assertEqual(window.size().height(), 1080)
            finally:
                window.close()
                app.processEvents()
        finally:
            if old is None:
                os.environ.pop("VYUK_PLATFORM", None)
            else:
                os.environ["VYUK_PLATFORM"] = old
            from core.platform import reset_backend_cache
            reset_backend_cache()


if __name__ == "__main__":
    unittest.main()
