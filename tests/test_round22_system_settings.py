import ctypes
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from core import skills_desktop_prefs as prefs
from core import skills_display_settings as display
from core import skills_media_audio as media_audio
from core import skills_network_display_input as ndi
from core import skills_network_wifi_net as wifi
from core import skills_system3_power as syspower
from core import skills_system3_security as security
from core import skills_system_services_power as plans_mod
from core import skills_system_tuning as tuning
from core.desktop import control_plus_desktop as plus_desktop
from core.desktop import control_plus_volume_network as plus_net
from core.desktop import control_system as control
from core.number_parse import parse_whole_number


class _FakeRegKey:
    def __init__(self, reg, path):
        self._reg = reg
        self.path = path

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeWinreg:
    HKEY_CURRENT_USER = "HKCU"
    HKEY_LOCAL_MACHINE = "HKLM"
    REG_DWORD = 4
    REG_SZ = 1
    KEY_SET_VALUE = 2
    KEY_QUERY_VALUE = 1

    def __init__(self, store=None, fail_names=(), noop_names=()):
        self.store = dict(store or {})
        self.fail_names = set(fail_names)
        self.noop_names = set(noop_names)

    def OpenKey(self, root, path, reserved=0, access=0):
        return _FakeRegKey(self, path)

    def CreateKeyEx(self, root, path, reserved=0, access=0):
        return _FakeRegKey(self, path)

    def CloseKey(self, key):
        return None

    def SetValueEx(self, key, name, reserved, vtype, value):
        if name in self.fail_names:
            raise PermissionError("denied")
        if name in self.noop_names:
            return
        self.store[(key.path, name)] = (value, vtype)

    def QueryValueEx(self, key, name):
        if (key.path, name) not in self.store:
            raise FileNotFoundError("no such value")
        return self.store[(key.path, name)]


def _winreg_patch(fake):
    return mock.patch.dict(sys.modules, {"winreg": fake})


class TestWholeNumber(unittest.TestCase):
    def test_shapes(self):
        self.assertEqual(parse_whole_number(50), 50)
        self.assertEqual(parse_whole_number(50.0), 50)
        self.assertEqual(parse_whole_number("50"), 50)
        for bad in (50.9, True, False, float("inf"), float("nan"),
                    None, [50], "fifty"):
            self.assertIsNone(parse_whole_number(bad), bad)


class TestConfirmTruthiness(unittest.TestCase):
    def test_power_string_confirm_never_runs(self):
        for bad in ("false", "no", "yes", 1, [True]):
            with mock.patch.object(control, "_is_windows",
                                   return_value=True), \
                    mock.patch.object(control.subprocess, "run") as run:
                out = control.power_control("shutdown", confirm=bad)
            self.assertIn("needs confirmation", out, bad)
            run.assert_not_called()

    def test_power_action_shape(self):
        self.assertIn("Unknown power action",
                      control.power_control(123, confirm=True))

    def test_resolution_string_confirm(self):
        out = ndi.set_resolution(1, 1920, 1080, confirm="false")
        self.assertIn("needs the user's OK", out)

    def test_wifi_string_confirms(self):
        self.assertIn("needs the user's OK",
                      wifi.connect_wifi("Home", confirm="false"))
        self.assertIn("needs the user's OK",
                      wifi.forget_wifi("Home", confirm="no"))
        self.assertIn("needs the user's OK",
                      wifi.restart_wifi_adapter(confirm="false"))
        self.assertIn("needs the user's OK",
                      wifi.ip_renew(confirm="false"))

    def test_power_setting_string_confirms(self):
        self.assertIn("needs the user's OK",
                      syspower.hibernate_setting("off", confirm="false"))
        self.assertIn("needs the user's OK",
                      syspower.fast_startup_control("off",
                                                    confirm="false"))
        self.assertIn("needs the user's OK",
                      plans_mod.power_plans("set", "Balanced",
                                            confirm="false"))
        self.assertIn("needs the user's OK",
                      security.firewall_control("disable",
                                                confirm="false"))
        self.assertIn("needs the user's OK",
                      tuning.mic_control("unmute", confirm="false"))

    def test_non_string_actions_refuse_plainly(self):
        self.assertIn("Unknown", syspower.hibernate_setting(123))
        self.assertIn("Unknown", syspower.fast_startup_control(123))
        self.assertIn("Unknown", plans_mod.power_plans(123))
        self.assertIn("Unknown", security.firewall_control(123))
        self.assertIn("Unknown", tuning.mic_control(123))
        self.assertIn("Unknown", prefs.keep_awake(123))
        self.assertIn("Unknown", prefs.toggle_dark_mode(123))
        self.assertIn("Unknown", media_audio.set_microphone_mute(123))
        self.assertIn("network name",
                      wifi.connect_wifi(123, confirm=True))
        self.assertIn("network name",
                      wifi.forget_wifi(123, confirm=True))
        self.assertIn("Unknown", plus_net.network_control(123))
        self.assertIn("Unknown", plus_desktop.display_control(123))
        self.assertIn("Unknown", ndi.mouse_settings(123))


class TestBrightness(unittest.TestCase):
    def _run_with(self, stdout):
        proc = subprocess.CompletedProcess([], 0, stdout, "")
        with mock.patch.object(control, "_is_windows",
                               return_value=True), \
                mock.patch.object(control.subprocess, "run",
                                  return_value=proc):
            return str(control.set_brightness(50))

    def test_zero_monitors_is_failure_not_success(self):
        out = self._run_with("")
        self.assertIn("no monitor brightness controls", out)
        self.assertIn("nothing was changed", out)

    def test_second_monitor_mismatch_caught(self):
        out = self._run_with(
            "RESULT=0\nRESULT=0\nCURRENT=50\nCURRENT=80\n")
        self.assertIn("50%, 80%", out)
        self.assertNotIn("confirmed", out)

    def test_all_monitors_verified(self):
        out = self._run_with(
            "RESULT=0\nRESULT=0\nCURRENT=50\nCURRENT=50\n")
        self.assertIn("every monitor", out)
        self.assertIn("confirmed at 50%", out)

    def test_partial_readback_unverified(self):
        out = self._run_with("RESULT=0\nRESULT=0\nCURRENT=50\n")
        self.assertIn("1 of 2", out)
        self.assertIn("could not be read back", out)

    def test_negative_result_is_failure(self):
        out = self._run_with("RESULT=-5\nCURRENT=50\n")
        self.assertIn("failure (returned -5)", out)

    def test_shapes_refuse(self):
        for bad in (True, 50.9, float("inf"), None):
            self.assertIn("whole number",
                          str(control.set_brightness(bad)), bad)


class TestDarkMode(unittest.TestCase):
    KEY = prefs._PERSONALIZE_KEY

    def _store(self, apps=1, system=1):
        return {(self.KEY, "AppsUseLightTheme"): (apps, 4),
                (self.KEY, "SystemUsesLightTheme"): (system, 4)}

    def test_system_noop_reverts_and_reports(self):
        fake = _FakeWinreg(self._store(), noop_names={
            "SystemUsesLightTheme"})
        with mock.patch.object(prefs, "_is_windows",
                               return_value=True), _winreg_patch(fake):
            out = prefs.toggle_dark_mode("dark")
        self.assertIn("did not fully take effect", out)
        self.assertIn("put back", out)
        self.assertEqual(
            fake.store[(self.KEY, "AppsUseLightTheme")][0], 1)

    def test_partial_write_failure_reverts_first(self):
        fake = _FakeWinreg(self._store(), fail_names={
            "SystemUsesLightTheme"})
        with mock.patch.object(prefs, "_is_windows",
                               return_value=True), _winreg_patch(fake):
            out = prefs.toggle_dark_mode("dark")
        self.assertIn("Could not change", out)
        self.assertEqual(
            fake.store[(self.KEY, "AppsUseLightTheme")][0], 1)

    def test_weird_registry_shapes_do_not_crash(self):
        for value in ([0], None, b"\x00", "0", 2, True):
            fake = _FakeWinreg(self._store(apps=value))
            with _winreg_patch(fake):
                self.assertIsNone(prefs._read_light_theme(), value)

    def test_both_values_verified(self):
        fake = _FakeWinreg(self._store())
        with mock.patch.object(prefs, "_is_windows",
                               return_value=True), _winreg_patch(fake):
            out = prefs.toggle_dark_mode("dark")
        self.assertIn("Dark mode is now on", out)
        self.assertEqual(
            fake.store[(self.KEY, "SystemUsesLightTheme")][0], 0)


class TestWallpaper(unittest.TestCase):
    def _image(self, tmp, name="pic.png"):
        path = pathlib.Path(tmp) / name
        path.write_bytes(b"\x89PNG")
        return path

    def test_non_image_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "notes.txt"
            path.write_text("hello")
            with mock.patch.object(prefs, "_is_windows",
                                   return_value=True):
                out = prefs.set_wallpaper(str(path))
            self.assertIn("does not look like a wallpaper image",
                          str(out))

    def test_legacy_spi_failure_restores_style(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = self._image(tmp)
            store = {(prefs._DESKTOP_KEY, "WallpaperStyle"): ("10", 1),
                     (prefs._DESKTOP_KEY, "TileWallpaper"): ("0", 1)}
            fake = _FakeWinreg(store)
            windll = types.SimpleNamespace(user32=types.SimpleNamespace(
                SystemParametersInfoW=lambda *a: 0))
            with mock.patch.object(prefs, "_is_windows",
                                   return_value=True), \
                    _winreg_patch(fake), \
                    mock.patch.object(ctypes, "windll", windll,
                                      create=True), \
                    mock.patch("core.wallpaper.save_previous_wallpaper",
                               return_value={"saved": True}):
                out = prefs.set_wallpaper(str(image), style="tile")
            self.assertIn("left unchanged", str(out))
            self.assertEqual(
                fake.store[(prefs._DESKTOP_KEY, "WallpaperStyle")][0],
                "10")
            self.assertEqual(
                fake.store[(prefs._DESKTOP_KEY, "TileWallpaper")][0],
                "0")

    def test_relative_path_resolved_absolute(self):
        with tempfile.TemporaryDirectory() as tmp:
            image = self._image(tmp)
            store = {(prefs._DESKTOP_KEY, "WallpaperStyle"): ("10", 1),
                     (prefs._DESKTOP_KEY, "TileWallpaper"): ("0", 1),
                     (prefs._DESKTOP_KEY, "Wallpaper"): (str(image), 1)}
            fake = _FakeWinreg(store)
            seen = []

            def spi(action, a, path, flags):
                seen.append(path)
                return 1

            windll = types.SimpleNamespace(user32=types.SimpleNamespace(
                SystemParametersInfoW=spi))
            with mock.patch.object(prefs, "_is_windows",
                                   return_value=True), \
                    _winreg_patch(fake), \
                    mock.patch.object(ctypes, "windll", windll,
                                      create=True), \
                    mock.patch("core.wallpaper.save_previous_wallpaper",
                               return_value={"saved": True}), \
                    mock.patch.object(pathlib.Path, "cwd",
                                      return_value=pathlib.Path(tmp)):
                import os
                old = os.getcwd()
                os.chdir(tmp)
                try:
                    out = prefs.set_wallpaper("pic.png")
                finally:
                    os.chdir(old)
            self.assertIn("Wallpaper set to", str(out))
            self.assertTrue(pathlib.Path(seen[0]).is_absolute(), seen)

    def test_display_control_non_image_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "script.py"
            path.write_text("x = 1")
            with mock.patch.object(plus_desktop, "_is_windows",
                                   return_value=True):
                out = plus_desktop.display_control(
                    "set_wallpaper", str(path))
            self.assertIn("does not look like a wallpaper image",
                          str(out))


class TestDisplayRevert(unittest.TestCase):
    def test_refresh_mismatch_reverts(self):
        current = {"width": 1920, "height": 1080, "bpp": 32, "hz": 60,
                   "orientation": 0}
        after = dict(current, hz=75)
        modes = [dict(current), dict(current, hz=120)]
        applied = []
        with mock.patch.object(display, "_is_windows",
                               return_value=True), \
                mock.patch.object(display, "_primary_display",
                                  return_value={"device": "D1"}), \
                mock.patch.object(display, "_read_current_mode",
                                  side_effect=[current, after]), \
                mock.patch.object(display, "_enumerate_modes",
                                  return_value=modes), \
                mock.patch.object(
                    display, "_apply_mode",
                    side_effect=lambda device, **kw: applied.append(kw)
                    or 0):
            out = display.set_refresh_rate(120)
        self.assertIn("put the previous 60 Hz back", out)
        self.assertEqual(applied, [{"hz": 120}, {"hz": 60}])

    def test_refresh_shapes(self):
        with mock.patch.object(display, "_is_windows",
                               return_value=True):
            for bad in (59.94, True, float("inf")):
                self.assertIn("whole number",
                              display.set_refresh_rate(bad), bad)
                self.assertIn("0, 90, 180 or 270",
                              display.set_screen_rotation(bad), bad)

    def test_rotation_mismatch_reverts(self):
        current = {"width": 1920, "height": 1080, "bpp": 32, "hz": 60,
                   "orientation": 0}
        after = dict(current, orientation=2)
        applied = []
        with mock.patch.object(display, "_is_windows",
                               return_value=True), \
                mock.patch.object(display, "_primary_display",
                                  return_value={"device": "D1"}), \
                mock.patch.object(display, "_read_current_mode",
                                  side_effect=[current, after]), \
                mock.patch.object(
                    display, "_apply_mode",
                    side_effect=lambda device, **kw: applied.append(kw)
                    or 0):
            out = display.set_screen_rotation(90)
        self.assertIn("put the previous 0", out)
        self.assertEqual(applied[-1]["orientation"], 0)
        self.assertEqual(applied[-1]["width"], 1920)

    def test_supported_rates_skips_weird_hz(self):
        modes = [{"width": 1920, "height": 1080, "bpp": 32, "hz": hz}
                 for hz in (60, "120", None, True, 59.94, float("inf"))]
        self.assertEqual(
            display._supported_rates(modes, 1920, 1080, 32), [60])


class _FakeDevMode(ctypes.Structure):
    _fields_ = [("dmPelsWidth", ctypes.c_ulong),
                ("dmPelsHeight", ctypes.c_ulong),
                ("dmFields", ctypes.c_ulong)]

    def __init__(self, width, height):
        super().__init__(width, height, 0)


class TestResolution(unittest.TestCase):
    def _run(self, devmodes, codes):
        calls = []

        def change(device, dm_ref, a, flags, b):
            calls.append(flags)
            return codes.pop(0)

        windll = types.SimpleNamespace(user32=types.SimpleNamespace(
            ChangeDisplaySettingsExW=change))
        with mock.patch.object(ndi, "_is_windows", return_value=True), \
                mock.patch.object(
                    ndi, "_monitor_details",
                    return_value=[{"device": "D1"}]), \
                mock.patch.object(ndi, "_devmode_for",
                                  side_effect=devmodes), \
                mock.patch.object(ctypes, "windll", windll,
                                  create=True):
            out = ndi.set_resolution(1, 2560, 1440, confirm=True)
        return out, calls

    def test_unreadable_readback_is_unverified_wording(self):
        out, _calls = self._run(
            [_FakeDevMode(1920, 1080), None], [0, 0])
        self.assertIn("could not be read back to confirm", out)

    def test_mismatch_reverts(self):
        out, calls = self._run(
            [_FakeDevMode(1920, 1080), _FakeDevMode(1280, 720),
             _FakeDevMode(1280, 720)], [0, 0, 0])
        self.assertIn("put the previous 1920", out)
        self.assertEqual(len(calls), 3)

    def test_restart_code_named(self):
        out, _calls = self._run([_FakeDevMode(1920, 1080)], [0, 1])
        self.assertIn("needs a restart", out)
        self.assertIn("still 1920", out)

    def test_already_there_and_shapes(self):
        out, calls = self._run([_FakeDevMode(2560, 1440)], [])
        self.assertIn("already at", out)
        self.assertEqual(calls, [])
        for bad in (True, 1920.9, float("inf")):
            self.assertIn(
                "monitor number",
                ndi.set_resolution(1, bad, 1080, confirm=True), bad)


class TestMouseOpacityKeepAwake(unittest.TestCase):
    def test_opacity_shapes(self):
        for bad in (True, 50.9, float("inf"), None):
            self.assertIn("whole percentage",
                          ndi.window_opacity("Notepad", bad), bad)

    def test_mouse_verify_read_failure_is_unverified(self):
        def spi(action, a, value, flags):
            if action == 0x0070:
                return 0
            return 1

        windll = types.SimpleNamespace(user32=types.SimpleNamespace(
            SystemParametersInfoW=spi))
        with mock.patch.object(ndi, "_is_windows", return_value=True), \
                mock.patch.object(ctypes, "windll", windll,
                                  create=True):
            out = ndi.mouse_settings("set", 10)
        self.assertIn("could not be read back to confirm", out)

    def test_mouse_speed_shapes(self):
        with mock.patch.object(ndi, "_is_windows", return_value=True):
            for bad in (True, 10.5, float("inf")):
                self.assertIn("whole number",
                              ndi.mouse_settings("set", bad), bad)

    def test_keep_awake_bounds(self):
        with mock.patch.object(prefs, "_is_windows",
                               return_value=True):
            for bad in (True, 1.5, float("inf")):
                self.assertIn("whole number",
                              prefs.keep_awake("start", bad), bad)
            self.assertIn("capped at 10080",
                          prefs.keep_awake("start", 10081))


class TestWifi(unittest.TestCase):
    def test_validation_before_any_change(self):
        with mock.patch.object(wifi, "_is_windows", return_value=True), \
                mock.patch.object(wifi, "_run") as run:
            self.assertIn("too long", wifi.connect_wifi(
                "x" * 40, confirm=True))
            self.assertIn("cannot be a WPA password",
                          wifi.connect_wifi("Home", "abc", confirm=True))
            self.assertIn("needs to be text", wifi.connect_wifi(
                "Home", 12345678, confirm=True))
        run.assert_not_called()

    def test_existing_profile_not_overwritten_by_open(self):
        calls = []

        def fake_run(args, timeout=30):
            calls.append(args)
            return 0, "ok"

        with mock.patch.object(wifi, "_is_windows", return_value=True), \
                mock.patch.object(wifi, "_run", side_effect=fake_run), \
                mock.patch.object(wifi, "_verify_wifi_connection",
                                  return_value="Connected to 'Home' "
                                               "(verified)."):
            out = wifi.connect_wifi("Home", confirm=True)
        self.assertIn("verified", out)
        self.assertFalse(any("add" in args for args in calls), calls)

    def test_replacement_disclosed_on_connect_failure(self):
        def fake_run(args, timeout=30):
            if "show" in args:
                return 0, "profile"
            if "add" in args:
                return 0, "added"
            if "connect" in args:
                return 1, "failed"
            return 0, ""

        with mock.patch.object(wifi, "_is_windows", return_value=True), \
                mock.patch.object(wifi, "_run", side_effect=fake_run):
            out = wifi.connect_wifi("Home", "password123",
                                    confirm=True)
        self.assertIn("previous saved profile", out)
        self.assertIn("was replaced", out)

    def test_restart_retries_enable_once(self):
        results = [(0, ""), (1, "busy"), (0, "")]
        calls = []

        def fake_run(args, timeout=30):
            calls.append(args)
            return results.pop(0)

        with mock.patch.object(wifi, "_is_windows", return_value=True), \
                mock.patch.object(wifi, "_wifi_adapter_name",
                                  return_value="Wi-Fi 2"), \
                mock.patch.object(wifi, "_run", side_effect=fake_run), \
                mock.patch.object(wifi.time, "sleep", lambda s: None), \
                mock.patch.object(wifi, "wifi_adapter_state",
                                  return_value="enabled"):
            out = wifi.restart_wifi_adapter(confirm=True)
        enables = [a for a in calls if "admin=enable" in a]
        self.assertEqual(len(enables), 2)
        self.assertNotIn("still be off", out)

    def test_network_control_discovers_adapter_name(self):
        seen = []

        def fake_run(args, **kwargs):
            seen.append(args)
            return subprocess.CompletedProcess(args, 0, "", "")

        with mock.patch.object(plus_net, "_is_windows",
                               return_value=True), \
                mock.patch.object(plus_net.subprocess, "run",
                                  side_effect=fake_run), \
                mock.patch("core.skills_network_wifi_net."
                           "_wifi_adapter_name",
                           return_value="WLAN"), \
                mock.patch("core.tool_outcome.wifi_adapter_state",
                           return_value=(True, "WLAN enabled")):
            out = plus_net.network_control("wifi_on")
        self.assertIn("enabled", str(out))
        self.assertIn("WLAN", seen[0])

    def test_ip_renew_apipa_is_not_success(self):
        def fake_run(args, timeout=30):
            if "/release" in args:
                return 0, ""
            return 0, "IPv4 Address. . . : 169.254.10.20"

        with mock.patch.object(wifi, "_is_windows", return_value=True), \
                mock.patch.object(wifi, "_run", side_effect=fake_run):
            out = wifi.ip_renew(confirm=True)
        self.assertIn("no DHCP server answered", out)
        self.assertNotIn("released and renewed", out)

    def test_ip_renew_prefers_real_address(self):
        def fake_run(args, timeout=30):
            if "/release" in args:
                return 0, ""
            return 0, ("IPv4 Address. . . : 169.254.10.20\n"
                       "IPv4 Address. . . : 192.168.1.5")

        with mock.patch.object(wifi, "_is_windows", return_value=True), \
                mock.patch.object(wifi, "_run", side_effect=fake_run):
            out = wifi.ip_renew(confirm=True)
        self.assertIn("192.168.1.5", out)


_PLANS = (
    "Power Scheme GUID: 381b4222-f694-41f0-9685-ff5bb260df2e  "
    "(Balanced) *\n"
    "Power Scheme GUID: 8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c  "
    "(High performance)\n"
    "Power Scheme GUID: e9a42b02-d5df-448d-aa00-03f14749eb61  "
    "(Ultimate Performance)\n")


class TestPowerPlans(unittest.TestCase):
    def _run_plans(self, plan, after):
        calls = []

        def fake_run(args, timeout=30):
            calls.append(args)
            if "/list" in args:
                listing = _PLANS if len(calls) == 1 else after
                return 0, listing, ""
            return 0, "", ""

        with mock.patch.object(plans_mod, "_is_macos",
                               return_value=False), \
                mock.patch.object(plans_mod, "_is_windows",
                                  return_value=True), \
                mock.patch.object(plans_mod, "_run",
                                  side_effect=fake_run):
            out = plans_mod.power_plans("set", plan, confirm=True)
        return out, calls

    def test_settings_label_parenthetical_matches(self):
        after = _PLANS.replace("(Balanced) *", "(Balanced)").replace(
            "(High performance)", "(High performance) *")
        out, _calls = self._run_plans("Balanced (recommended)", after)
        self.assertIn("already the active", out)

    def test_exact_match_beats_substring_ambiguity(self):
        after = _PLANS.replace("(Balanced) *", "(Balanced)").replace(
            "(Ultimate Performance)", "(Ultimate Performance) *")
        out, calls = self._run_plans("Ultimate Performance", after)
        self.assertIn("switched", out)
        self.assertIn("e9a42b02", " ".join(calls[1]))

    def test_mismatch_reverts_to_previous(self):
        after = _PLANS.replace("(Balanced) *", "(Balanced)").replace(
            "(Ultimate Performance)", "(Ultimate Performance) *")
        out, calls = self._run_plans("High performance", after)
        self.assertIn("did not take effect", out)
        self.assertIn("put the previous plan 'Balanced' back", out)
        self.assertIn("381b4222", " ".join(calls[-1]))


class TestFastStartupHibernate(unittest.TestCase):
    def _fake(self, hibernate, hiberboot):
        store = {}
        if hibernate is not None:
            store[(syspower._POWER_KEY, "HibernateEnabled")] = (
                hibernate, 4)
        if hiberboot is not None:
            store[(syspower._SESSION_POWER_KEY,
                   "HiberbootEnabled")] = (hiberboot, 4)
        return _FakeWinreg(store)

    def test_status_hibernate_off_not_default_on(self):
        fake = self._fake(0, None)
        with mock.patch.object(syspower, "_is_macos",
                               return_value=False), \
                mock.patch.object(syspower, "_is_windows",
                                  return_value=True), \
                _winreg_patch(fake):
            out = syspower.fast_startup_control("status")
        self.assertIn("cannot work", out)
        self.assertNotIn("default applies", out)

    def test_set_on_with_hibernate_off_disclosed(self):
        fake = self._fake(0, 0)
        with mock.patch.object(syspower, "_is_macos",
                               return_value=False), \
                mock.patch.object(syspower, "_is_windows",
                                  return_value=True), \
                _winreg_patch(fake):
            out = syspower.fast_startup_control("on", confirm=True)
        self.assertIn("will not actually work", out)

    def test_dword_weird_shape(self):
        fake = self._fake("1", None)
        with _winreg_patch(fake):
            value, problem = syspower._read_dword(
                syspower._POWER_KEY, "HibernateEnabled")
        self.assertIsNone(value)
        self.assertIn("not a plain", problem)


class TestFirewall(unittest.TestCase):
    def test_mismatch_restores_prior_profiles(self):
        reads = [
            (0, [["Domain", "True"], ["Private", "True"],
                 ["Public", "True"]], ""),
            (0, [["Domain", "False"], ["Private", "True"],
                 ["Public", "False"]], ""),
        ]
        runs = []

        def fake_run(args, timeout=60):
            runs.append(args)
            return 0, "", ""

        with mock.patch.object(security, "_is_macos",
                               return_value=False), \
                mock.patch.object(security, "_is_windows",
                                  return_value=True), \
                mock.patch.object(security, "_ps_structured",
                                  side_effect=reads), \
                mock.patch.object(security, "_run",
                                  side_effect=fake_run):
            out = security.firewall_control("disable", confirm=True)
        self.assertIn("not uniformly off", out)
        self.assertIn("put every profile back", out)
        joined = " ".join(" ".join(a) for a in runs)
        self.assertIn("-Enabled $true", joined)


class _FakeMic:
    def __init__(self, muted=False, scalar=0.5):
        self.muted = muted
        self.scalar = scalar
        self.set_calls = []

    def GetMute(self):
        return self.muted

    def GetMasterVolumeLevelScalar(self):
        return self.scalar

    def SetMute(self, value, ctx):
        self.set_calls.append(value)
        self.muted = bool(value)

    def SetMasterVolumeLevelScalar(self, value, ctx):
        self.scalar = value


class TestMic(unittest.TestCase):
    def test_state_shapes(self):
        with self.assertRaises(ValueError):
            tuning._mic_state(_FakeMic(muted="false"))
        with self.assertRaises(ValueError):
            tuning._mic_state(_FakeMic(scalar=1.5))
        with self.assertRaises(ValueError):
            tuning._mic_state(_FakeMic(scalar=float("nan")))
        self.assertEqual(tuning._mic_state(_FakeMic(True, 0.5)),
                         (True, 50))

    def test_level_shapes(self):
        mic = _FakeMic()
        with mock.patch.object(tuning, "_is_macos",
                               return_value=False), \
                mock.patch.object(tuning, "_is_windows",
                                  return_value=True), \
                mock.patch.object(tuning, "_pycaw_mic_volume",
                                  return_value=mic):
            for bad in (True, 50.9, float("inf")):
                self.assertIn(
                    "whole number",
                    tuning.mic_control("set_level", bad,
                                       confirm=True), bad)

    def test_set_microphone_mute_already_and_shape(self):
        mic = _FakeMic(muted=True)
        with mock.patch.object(media_audio, "_is_darwin",
                               return_value=False), \
                mock.patch.object(media_audio, "_is_windows",
                                  return_value=True), \
                mock.patch.object(media_audio, "_microphone_volume",
                                  return_value=(mic, None)):
            out = media_audio.set_microphone_mute("mute")
        self.assertIn("already MUTED", out)
        self.assertEqual(mic.set_calls, [])

    def test_set_microphone_mute_classification_parity(self):
        from core.funnel import tool_classification as tc

        self.assertIn("set_microphone_mute", tc._TIER_TABLE)
        self.assertNotIn("set_microphone_mute", tc._FREE_BY_DESIGN)


if __name__ == "__main__":
    unittest.main()
