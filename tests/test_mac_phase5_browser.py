"""Mac Phase 5 — Browser on Mac.

Tests for the Mac native-messaging host: extension ids (Tier 5
GenerateId, ported), darwin registration in install_register.py,
the frozen bridge-host dispatch in main.py, the Mac app-data home
for the browser leg, the Mac host_launcher twin, darwin browser
detection / Chrome launch, and the dom_box rung + denylist gate
on Mac.

Linux-tested only (VYUK_PLATFORM=darwin / sys.platform patching
+ faked HOME) — the live Mac parts stay UNVERIFIED (D-MAC-6).
"""

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.browser import install_register as reg  # noqa: E402
from core.browser import (  # noqa: E402
    bridge_host,
    browser_host_channel,
    denylist,
    extension_ids,
    site_grants,
)

DEV_ID = "dhijpihjphegakcmkihpofcdlododgdh"
FIREFOX_ID = "vyuk-browser-bridge@ththeaayur.github.io"


@pytest.fixture()
def mac_home(tmp_path, monkeypatch):
    """A fake macOS home: $HOME points at tmp, sys.platform reads
    darwin. Both revert after the test (no module-level env)."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(sys, "platform", "darwin")
    return tmp_path


def _app_support(home):
    return Path(home) / "Library" / "Application Support"


# -- 5a: extension ids ---------------------------------------------

class TestExtensionIds:
    def test_dev_id_derives_from_manifest_key(self):
        assert extension_ids.dev_extension_id() == DEV_ID
        assert extension_ids.is_valid_chrome_extension_id(DEV_ID)

    def test_resolve_order_explicit_config_dev(self):
        ids = extension_ids.resolve_extension_ids()
        assert ids["chrome"] == DEV_ID
        assert ids["edge"] == DEV_ID
        assert ids["firefox"] == FIREFOX_ID

    def test_resolve_explicit_wins(self):
        other = "b" * 32
        ids = extension_ids.resolve_extension_ids(
            explicit={"chrome": other})
        assert ids["chrome"] == other
        assert ids["edge"] == DEV_ID  # untouched browser keeps dev id

    def test_bad_key_gives_no_id(self):
        assert extension_ids.extension_id_from_key(None) is None
        assert extension_ids.extension_id_from_key("not-base64!!") is None
        assert extension_ids.extension_id_from_key("") is None

    def test_pem_wrapped_key_unwraps(self):
        import base64
        raw = base64.b64decode(
            json.loads((ROOT / "browser_extension" / "manifest.json")
                       .read_text(encoding="utf-8"))["key"])
        pem = ("-----BEGIN PUBLIC KEY-----\n"
               + base64.b64encode(raw).decode() + "\n"
               + "-----END PUBLIC KEY-----\n")
        assert extension_ids.extension_id_from_key(pem) == DEV_ID

    def test_allowed_origins_for(self):
        origins = extension_ids.allowed_origins_for(
            {"chrome": DEV_ID, "edge": None, "firefox": FIREFOX_ID})
        assert origins == [f"chrome-extension://{DEV_ID}/",
                           f"moz-extension://{FIREFOX_ID}/"]


# -- 5a: darwin registration ---------------------------------------

class TestDarwinRegistration:
    def test_writes_three_manifests_and_config(self, mac_home):
        ok, message = reg.register_browser_host(
            python_path="/usr/bin/python3")
        assert ok, message
        base = _app_support(mac_home)
        chrome = json.loads(
            (base / "Google" / "Chrome" / "NativeMessagingHosts"
             / "com.vyuk.browser_host.json").read_text())
        assert chrome["name"] == "com.vyuk.browser_host"
        assert chrome["type"] == "stdio"
        assert chrome["allowed_origins"] == [
            f"chrome-extension://{DEV_ID}/"]
        assert chrome["path"].endswith(
            "browser_extension/host_launcher")
        edge = json.loads(
            (base / "Microsoft Edge" / "NativeMessagingHosts"
             / "com.vyuk.browser_host.json").read_text())
        assert edge["allowed_origins"] == chrome["allowed_origins"]
        firefox = json.loads(
            (base / "Mozilla" / "NativeMessagingHosts"
             / "com.vyuk.browser_host.json").read_text())
        assert firefox["allowed_extensions"] == [FIREFOX_ID]
        assert "allowed_origins" not in firefox
        config = json.loads(
            (base / "VYUK" / "browser_host.json").read_text())
        assert config["python_path"] == "/usr/bin/python3"
        assert config["frozen"] is False
        assert config["launcher"] == chrome["path"]
        assert reg.read_python_path() == "/usr/bin/python3"
        assert reg.read_browser_host_config()["host_name"] == (
            "com.vyuk.browser_host")

    def test_refuses_when_no_id_anywhere(self, mac_home, monkeypatch):
        monkeypatch.setattr(
            extension_ids, "resolve_extension_ids",
            lambda explicit=None, manifest_path=None, config_path=None: (
                {"chrome": None, "edge": None, "firefox": None}))
        ok, message = reg.register_browser_host(
            python_path="/usr/bin/python3")
        assert not ok
        assert "refusing" in message
        assert not list(_app_support(mac_home).rglob("*.json"))

    def test_preserves_existing_origins(self, mac_home, monkeypatch):
        base = _app_support(mac_home)
        chrome_dir = base / "Google" / "Chrome" / "NativeMessagingHosts"
        chrome_dir.mkdir(parents=True)
        old_origin = "chrome-extension://" + "a" * 32 + "/"
        (chrome_dir / "com.vyuk.browser_host.json").write_text(
            json.dumps({"name": "com.vyuk.browser_host",
                        "description": "old",
                        "path": "/old/host_launcher",
                        "type": "stdio",
                        "allowed_origins": [old_origin]}))
        monkeypatch.setattr(
            extension_ids, "resolve_extension_ids",
            lambda explicit=None, manifest_path=None, config_path=None: (
                {"chrome": None, "edge": None, "firefox": None}))
        ok, message = reg.register_browser_host(
            python_path="/usr/bin/python3")
        assert ok, message
        chrome = json.loads(
            (chrome_dir / "com.vyuk.browser_host.json").read_text())
        assert chrome["allowed_origins"] == [old_origin]
        # Edge/Firefox had nothing to preserve: no manifests written.
        assert not (base / "Microsoft Edge" / "NativeMessagingHosts"
                    / "com.vyuk.browser_host.json").exists()
        assert not (base / "Mozilla" / "NativeMessagingHosts"
                    / "com.vyuk.browser_host.json").exists()
        # The config still lands (a working host stays registered).
        assert (base / "VYUK" / "browser_host.json").exists()

    def test_firefox_manifest_skipped_without_firefox_id(
            self, mac_home, monkeypatch):
        monkeypatch.setattr(
            extension_ids, "resolve_extension_ids",
            lambda explicit=None, manifest_path=None, config_path=None: (
                {"chrome": DEV_ID, "edge": DEV_ID, "firefox": None}))
        ok, message = reg.register_browser_host(
            python_path="/usr/bin/python3")
        assert ok, message
        base = _app_support(mac_home)
        assert (base / "Google" / "Chrome" / "NativeMessagingHosts"
                / "com.vyuk.browser_host.json").exists()
        assert not (base / "Mozilla" / "NativeMessagingHosts"
                    / "com.vyuk.browser_host.json").exists()

    def test_darwin_launcher_path_layouts(self, tmp_path):
        # Source layout: <root>/browser_extension/host_launcher.
        assert reg.darwin_launcher_path(tmp_path, frozen=False) == (
            tmp_path / "browser_extension" / "host_launcher")
        # Frozen .app layout, Resources candidate exists.
        app = tmp_path / "VYUK.app" / "Contents"
        launcher = (app / "Resources" / "browser_extension"
                    / "host_launcher")
        launcher.parent.mkdir(parents=True)
        launcher.write_bytes(b"fake")
        with mock.patch.object(sys, "executable",
                               str(app / "MacOS" / "vyuk")):
            assert reg.darwin_launcher_path(
                app / "MacOS", frozen=True) == launcher

    def test_non_darwin_still_windows_only(self):
        ok, message = reg.register_browser_host()
        assert not ok
        assert message == "browser host registration is Windows-only"
        assert reg.read_python_path() is None

    def test_resolve_host_manifest_refuses_empty(self, tmp_path,
                                                  monkeypatch):
        monkeypatch.setattr(
            extension_ids, "resolve_extension_ids",
            lambda explicit=None, manifest_path=None, config_path=None: (
                {"chrome": None, "edge": None, "firefox": None}))
        manifest, origins, _note = reg.resolve_host_manifest(
            "com.vyuk.browser_host", "/x/host_launcher",
            manifest_path=tmp_path / "nope.json")
        assert origins == []
        assert manifest["allowed_origins"] == []

    def test_darwin_manifest_dir_rejects_unknown_browser(self):
        with pytest.raises(ValueError):
            reg.darwin_manifest_dir("safari")


# -- 5a: main.py frozen dispatch + Mac app-data home ---------------

class TestMainDispatchAndAppData:
    def test_main_dispatch_serves_bridge_host_not_gui(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "main.py"), "-m",
             "core.browser.bridge_host", "chrome-extension://x/"],
            stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=30, cwd=str(ROOT))
        # The dispatch fired (bridge_host ran, then exited on the
        # missing rendezvous) instead of launching the Qt GUI —
        # a GUI launch would hang until the timeout.
        assert "bridge_host:" in proc.stderr
        assert "VYUK not running" in proc.stderr

    def test_browser_leg_paths_agree_on_darwin(self, mac_home):
        base = _app_support(mac_home) / "VYUK"
        assert bridge_host.rendezvous_path() == (
            base / "browser_host.json")
        assert browser_host_channel.rendezvous_path() == (
            base / "browser_host.json")
        assert denylist.denylist_path() == (
            base / "browser_denylist.json")
        assert site_grants.grants_path() == (
            base / "browser_site_grants.json")

    def test_browser_leg_paths_unchanged_off_darwin(self, tmp_path,
                                                    monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.delenv("APPDATA", raising=False)
        assert bridge_host.rendezvous_path() == (
            tmp_path / "AppData" / "Roaming" / "browser_host.json")
        assert denylist.denylist_path() == (
            tmp_path / "AppData" / "Roaming" / "browser_denylist.json")


# -- 5c: darwin browser detection + Chrome launch ------------------

class TestDarwinBrowserDetection:
    def test_detect_browser_finds_mac_chrome(self, tmp_path, monkeypatch):
        from core.browser import extension_route as route
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(route.shutil, "which", lambda name: None)
        chrome = (tmp_path / "Applications" / "Google Chrome.app"
                  / "Contents" / "MacOS" / "Google Chrome")
        chrome.parent.mkdir(parents=True)
        chrome.write_bytes(b"fake")
        assert route.detect_browser() == "chrome"

    def test_detect_browser_none_when_no_browser(self, tmp_path,
                                                 monkeypatch):
        from core.browser import extension_route as route
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(route.shutil, "which", lambda name: None)
        assert route.detect_browser() is None

    def test_detect_browser_windows_paths_unchanged(self, monkeypatch):
        from core.browser import extension_route as route
        monkeypatch.setattr(sys, "platform", "win32")
        paths = route._browser_paths()
        assert paths["chrome"][0].endswith("chrome.exe")
        monkeypatch.setattr(sys, "platform", "linux")
        assert route._browser_paths() == {}

    def test_find_chrome_exe_darwin(self, tmp_path, monkeypatch):
        from core.desktop import browser_enable as be
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(be.shutil, "which", lambda name: None)
        chrome = (tmp_path / "Applications" / "Google Chrome.app"
                  / "Contents" / "MacOS" / "Google Chrome")
        chrome.parent.mkdir(parents=True)
        chrome.write_bytes(b"fake")
        assert be._find_chrome_exe() == chrome

    def test_find_chrome_exe_darwin_none(self, tmp_path, monkeypatch):
        from core.desktop import browser_enable as be
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setattr(be.shutil, "which", lambda name: None)
        assert be._find_chrome_exe() is None

    def test_launch_argv_with_mac_exe(self):
        from core.desktop.browser_cdp import _launch_argv
        exe = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        argv = _launch_argv(exe, 9222, "/tmp/vyuk-debug-profile")
        assert argv == [exe, "--remote-debugging-port=9222",
                        "--user-data-dir=/tmp/vyuk-debug-profile"]

    def test_playwright_channel_still_chrome(self):
        # The CDP fallback drives the installed Chrome via
        # Playwright channel="chrome"; the channel is asserted,
        # never defaulted away — and Playwright resolves the
        # installed Chrome on macOS from /Applications itself.
        from core.desktop import browser_automation as ba

        class _FakeChromium:
            def __init__(self):
                self.calls = []

            def launch_persistent_context(self, profile_dir, **kw):
                self.calls.append((profile_dir, kw))
                return "CTX"

        fake = _FakeChromium()
        out = ba._launch_persistent_context(
            fake, "/tmp/prof", channel="chrome", headless=False)
        assert out == "CTX"
        assert fake.calls[0][1].get("channel") == "chrome"
        with pytest.raises(ValueError):
            ba._launch_persistent_context(fake, "/tmp/prof",
                                          channel="firefox")


# -- 5d: dom_box rung + denylist gate for browser captures -------

class TestDomBoxAndDenylistOnMac:
    def test_ensure_browser_extension_on_darwin(self, mac_home):
        from core.browser import extension_route as route
        from core.browser import browser_host_channel as channel_mod
        status = route.ensure_browser_extension()
        try:
            assert status["host_registered"], status["host_message"]
            assert status["channel_started"], status["channel_message"]
            assert status["probe_registered"]
            assert status["ready"]
            # The rendezvous file lands in the Mac app-data home
            # (5a), where the native host looks for it.
            rendezvous = channel_mod.rendezvous_path()
            assert rendezvous == (
                _app_support(mac_home) / "VYUK" / "browser_host.json")
            assert rendezvous.exists()
            # And the host manifests are where Chrome looks.
            assert ( _app_support(mac_home) / "Google" / "Chrome"
                    / "NativeMessagingHosts"
                    / "com.vyuk.browser_host.json").exists()
        finally:
            channel = route.get_channel()
            if channel is not None:
                try:
                    channel.stop()
                except Exception:  # noqa: BLE001 — best-effort
                    pass
            route.reset_for_tests()

    def test_dom_box_pick_on_darwin(self, monkeypatch):
        from core.click_anywhere_tool import pick_browser
        monkeypatch.setattr(sys, "platform", "darwin")
        observation = {
            "kind": "browser",
            "dom": {"children": [
                {"text": "Sign in", "attrs": {},
                 "box": {"x": 120, "y": 80, "w": 60, "h": 20}},
                {"text": "Sign out", "attrs": {},
                 "box": {"x": 300, "y": 80, "w": 60, "h": 20}},
            ]},
        }
        out = pick_browser(observation, "Sign in")
        assert out["status"] == "pick"
        assert out["rung"] == "dom_box"
        assert out["candidate"]["x"] == 120
        assert out["candidate"]["y"] == 80
        assert out["candidate"]["confidence"] == 0.9

    def test_denylist_blocks_extension_shaped_capture(self, monkeypatch):
        """The Phase 4 gate keeps covering browser captures: a
        capture_fn shaped like the extension's screenshot action
        (chrome.tabs.captureVisibleTab) never runs when the
        foreground is a denylisted process — the gate fires first."""
        from core.click_anywhere_tool import capture_grounding_shot
        reason = ("capture refused — the foreground window belongs "
                  "to '1Password', which is on the sensitive-window "
                  "denylist")
        monkeypatch.setattr(
            "core.capture_guard.foreground_capture_block",
            lambda: reason)
        called = []

        def extension_screenshot():
            called.append(True)
            return (b"\xff\xd8fake-jpeg", 800, 600, (0, 0, 800, 600))

        shot = capture_grounding_shot(capture_fn=extension_screenshot)
        assert shot == (None, reason)
        assert called == []

    def test_clean_foreground_lets_extension_capture_run(self, monkeypatch):
        from core.click_anywhere_tool import capture_grounding_shot
        monkeypatch.setattr(
            "core.capture_guard.foreground_capture_block",
            lambda: None)
        called = []

        def extension_screenshot():
            called.append(True)
            return (b"\xff\xd8fake-jpeg", 800, 600, (0, 0, 800, 600))

        shot = capture_grounding_shot(capture_fn=extension_screenshot)
        assert shot == (b"\xff\xd8fake-jpeg", 800, 600, (0, 0, 800, 600))
        assert called == [True]


# -- 5b: Mac host_launcher twin -------------------------------------

_FAKE_BRIDGE_HOST = '''"""Fake bridge host: echo every length-prefixed message back."""
import struct
import sys


def main(argv=None):
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    while True:
        header = inp.read(4)
        if len(header) < 4:
            return 0
        (length,) = struct.unpack("<I", header)
        payload = inp.read(length)
        if len(payload) < length:
            return 0
        out.write(struct.pack("<I", length) + payload)
        out.flush()


if __name__ == "__main__":
    raise SystemExit(main())
'''

_FAKE_FROZEN_VYUK = '''#!/usr/bin/env python3
"""Fake frozen vyuk: echoes framed messages with a FROZEN marker."""
import struct
import sys

inp, out = sys.stdin.buffer, sys.stdout.buffer
while True:
    header = inp.read(4)
    if len(header) < 4:
        break
    (length,) = struct.unpack("<I", header)
    payload = inp.read(length)
    if len(payload) < length:
        break
    out.write(struct.pack("<I", length + 7) + b"FROZEN:" + payload)
    out.flush()
'''


def _frame(payload: bytes) -> bytes:
    import struct
    return struct.pack("<I", len(payload)) + payload


@pytest.fixture(scope="module")
def launcher_bin(tmp_path_factory):
    """The Mac launcher, compiled on this Linux host (the C file
    is POSIX-only so the same source builds here). Skipped when
    no C compiler is available."""
    import shutil
    cc = shutil.which("cc") or shutil.which("gcc")
    if cc is None:
        pytest.skip("no C compiler available to build host_launcher_mac")
    out_dir = tmp_path_factory.mktemp("launcher")
    binary = out_dir / "host_launcher"
    src = ROOT / "browser_extension" / "host_launcher_mac.c"
    proc = subprocess.run(
        [cc, "-O2", "-Wall", "-Wextra", "-pthread", "-o", str(binary),
         str(src)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return binary


class TestMacHostLauncher:
    def _write_config(self, home, python_path):
        config_dir = home / "Library" / "Application Support" / "VYUK"
        config_dir.mkdir(parents=True, exist_ok=True)
        (config_dir / "browser_host.json").write_text(json.dumps(
            {"python_path": python_path, "install_root": "/x",
             "frozen": False, "launcher": "/x/host_launcher",
             "host_name": "com.vyuk.browser_host"}))

    def _source_layout(self, tmp_path, binary):
        root = tmp_path / "root"
        (root / "core" / "browser").mkdir(parents=True)
        (root / "core" / "__init__.py").write_text("")
        (root / "core" / "browser" / "__init__.py").write_text("")
        (root / "core" / "browser" / "bridge_host.py").write_text(
            _FAKE_BRIDGE_HOST)
        launcher_dir = root / "browser_extension"
        launcher_dir.mkdir(parents=True)
        launcher = launcher_dir / "host_launcher"
        launcher.write_bytes(binary.read_bytes())
        launcher.chmod(0o755)
        return root, launcher

    def test_source_layout_echo(self, tmp_path, monkeypatch,
                                launcher_bin):
        home = tmp_path / "home"
        self._write_config(home, sys.executable)
        monkeypatch.setenv("HOME", str(home))
        _root, launcher = self._source_layout(tmp_path, launcher_bin)
        msg = b'{"v": 1, "kind": "ping"}'
        proc = subprocess.run(
            [str(launcher), "chrome-extension://x/",
             "--parent-window=1"], input=_frame(msg),
            capture_output=True, timeout=15)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout == _frame(msg)
        assert proc.stderr == b""

    def test_unregistered_exits_2(self, tmp_path, monkeypatch,
                                  launcher_bin):
        home = tmp_path / "empty-home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        _root, launcher = self._source_layout(tmp_path, launcher_bin)
        proc = subprocess.run(
            [str(launcher)], input=b"", capture_output=True, timeout=15)
        assert proc.returncode == 2
        assert b"host not registered" in proc.stderr

    @pytest.mark.parametrize("bad_length", [0, 2 * 1024 * 1024])
    def test_bad_framing_exits_2(self, tmp_path, monkeypatch,
                                 launcher_bin, bad_length):
        import struct
        home = tmp_path / "home"
        self._write_config(home, sys.executable)
        monkeypatch.setenv("HOME", str(home))
        _root, launcher = self._source_layout(tmp_path, launcher_bin)
        proc = subprocess.run(
            [str(launcher)],
            input=struct.pack("<I", bad_length),
            capture_output=True, timeout=15)
        assert proc.returncode == 2
        assert b"bad native-message length" in proc.stderr

    def test_frozen_layout_uses_frozen_vyuk(self, tmp_path, monkeypatch,
                                            launcher_bin):
        home = tmp_path / "home"
        # python_path is deliberately bogus: the frozen binary
        # must be used instead, or the spawn fails.
        self._write_config(home, "/nonexistent/python3")
        monkeypatch.setenv("HOME", str(home))
        app = tmp_path / "VYUK.app" / "Contents"
        launcher_dir = app / "Resources" / "browser_extension"
        launcher_dir.mkdir(parents=True)
        launcher = launcher_dir / "host_launcher"
        launcher.write_bytes(launcher_bin.read_bytes())
        launcher.chmod(0o755)
        vyuk = app / "MacOS" / "vyuk"
        vyuk.parent.mkdir(parents=True, exist_ok=True)
        vyuk.write_text(_FAKE_FROZEN_VYUK)
        vyuk.chmod(0o755)
        msg = b"hello"
        proc = subprocess.run(
            [str(launcher), "chrome-extension://x/"], input=_frame(msg),
            capture_output=True, timeout=15)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout == _frame(b"FROZEN:" + msg)
