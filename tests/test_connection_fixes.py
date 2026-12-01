"""Tests for audio device filtering, Chrome toggle discovery, and host path resolution."""

import pathlib
import sys
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.browser import install_register as reg
from core.desktop import browser_enable as be
from core.desktop import browser_session as bs
from core.voice import audio as audio_mod
from core.voice import audio_devices_mic as mic_mod
from core.voice import audio_helpers as ah


class AudioGhostDeviceTests(unittest.TestCase):
    def test_unusable_names_and_wdmks_filtered(self):
        self.assertTrue(ah.is_unusable_device_name(""))
        self.assertTrue(ah.is_unusable_device_name("Input ()"))
        self.assertTrue(ah.is_unusable_device_name("Headphones ()"))
        self.assertFalse(ah.is_unusable_device_name("Microphone Array (Intel)"))

        hostapis = [{"name": "MME"}, {"name": "Windows WDM-KS"}]
        self.assertTrue(ah.is_unusable_audio_device(
            {"name": "Real Mic", "hostapi": 1}, hostapis))
        self.assertFalse(ah.is_unusable_audio_device(
            {"name": "Real Mic", "hostapi": 0}, hostapis))

    def test_resolve_drops_ghost_input_and_falls_back(self):
        devs = [
            {"name": "Input ()", "max_input_channels": 2},
            {"name": "Real Mic", "max_input_channels": 2},
        ]
        idx, name, note = ah.resolve_input_device(
            devs, 0, "Input ()", default_index=1)
        self.assertEqual(idx, 1)
        self.assertEqual(name, "Real Mic")
        self.assertIn("not available", note)

    def test_get_devices_filters_wdmks_and_ghosts(self):
        fake_sd = types.SimpleNamespace(
            query_hostapis=lambda: [{"name": "MME"}, {"name": "Windows WDM-KS"}],
            query_devices=lambda: [
                {"name": "Real Mic", "max_input_channels": 2, "max_output_channels": 0, "hostapi": 0},
                {"name": "Input ()", "max_input_channels": 2, "max_output_channels": 0, "hostapi": 0},
                {"name": "WDM Mic", "max_input_channels": 2, "max_output_channels": 0, "hostapi": 1},
                {"name": "Real Speakers", "max_input_channels": 0, "max_output_channels": 2, "hostapi": 0},
            ],
        )
        with mock.patch.object(mic_mod, "sd", fake_sd):
            devs = audio_mod.AudioManager.get_devices()
        self.assertEqual([d["name"] for d in devs["inputs"]], ["Real Mic"])
        self.assertEqual([d["name"] for d in devs["outputs"]], ["Real Speakers"])


class ChromeConnectionFixTests(unittest.TestCase):
    def test_toggle_discovery_handles_same_port_when_version_404s(self):
        with mock.patch.object(be, "_is_connected", return_value=False), \
                mock.patch.object(be, "_set_opt_in"), \
                mock.patch.object(be, "_port", return_value=9222), \
                mock.patch.object(be, "_probe_cdp", return_value=None), \
                mock.patch.object(be, "_read_devtools_active_port", return_value=9222), \
                mock.patch.object(be, "_cdp_handshake_toggle", return_value={
                    "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/abc",
                    "target": {"type": "browser"},
                }), \
                mock.patch.object(be, "_attach_and_verify", return_value={
                    "state": "attached", "message": "Attached via toggle",
                }) as attach_verify:
            result = be.enable_browser_control()
        self.assertEqual(result["state"], "attached")
        attach_verify.assert_called_once()
        self.assertEqual(attach_verify.call_args.kwargs["port"], 9222)

    def test_impl_attach_cdp_falls_back_to_toggle_ws_url(self):
        fake_page = types.SimpleNamespace(
            url="https://example.com",
            title=lambda: "Example",
            is_closed=lambda: False,
        )
        fake_context = types.SimpleNamespace(pages=[fake_page])
        fake_browser = types.SimpleNamespace(contexts=[fake_context])

        class _FakeChromium:
            def __init__(self):
                self.calls = []

            def connect_over_cdp(self, url, timeout=10_000):
                self.calls.append(url)
                if url.startswith("http://"):
                    raise RuntimeError("HTTP 404 /json/version")
                return fake_browser

        fake_chromium = _FakeChromium()
        fake_pw = types.SimpleNamespace(chromium=fake_chromium)
        with mock.patch.object(bs, "_real_chrome_attach_allowed", return_value=True), \
                mock.patch.object(bs, "_connected", return_value=False), \
                mock.patch.dict(bs._state, {"pw": fake_pw, "browser": None, "context": None, "page": None, "mode": None}), \
                mock.patch("core.desktop.browser_cdp._cdp_handshake_toggle", return_value={
                    "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/xyz",
                    "target": {"type": "browser"},
                }):
            msg = bs._impl_attach_cdp(port=9222)
        self.assertIn("Attached to your Chrome", msg)
        self.assertEqual(fake_chromium.calls, [
            "http://localhost:9222",
            "ws://127.0.0.1:9222/devtools/browser/xyz",
        ])

    def test_install_register_uses_repo_root_when_not_frozen(self):
        fake_winreg = types.SimpleNamespace(
            HKEY_CURRENT_USER="HKCU",
            REG_SZ=1,
            CreateKey=lambda root, sub: mock.MagicMock(__enter__=lambda s: s, __exit__=lambda *a: False),
            SetValueEx=lambda *a: None,
        )
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(sys, "frozen", False, create=True), \
                mock.patch.dict(sys.modules, {"winreg": fake_winreg}), \
                mock.patch.object(reg, "_write_manifest_file") as write_manifest:
            ok, msg = reg.register_browser_host(extension_id="testid")
        self.assertTrue(ok, msg)
        manifest_arg = write_manifest.call_args.args[0]
        expected_launcher = str(ROOT / "browser_extension" / "host_launcher.exe")
        self.assertEqual(manifest_arg["path"], expected_launcher)


if __name__ == "__main__":
    unittest.main()
