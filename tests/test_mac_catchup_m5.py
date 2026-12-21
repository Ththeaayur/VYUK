"""Mac catch-up M5 — browser on Mac, second edition.

Re-verifies the Phase 5 Mac host against the CURRENT extension
protocol (Tier 5 Group C, landed after the Dec 4 Mac fork), plus
the CDP paths after the browser-automation refactors, the M2
grant_site handoff, and the new doctor browser-host check.

Linux-tested only (no real Mac exists — D-MAC-6). The protocol
comparison itself lives in ~/workspace/VYUK-mac-catchup-m5.md;
what this file pins in code:

  * the extension id still derives from the CURRENT manifest key
    (dev id) and the store config still carries no Chrome/Edge id
    (so the dev id is what ships in the Mac manifest);
  * the new Tier 5 kinds flow through the Mac host unchanged:
    goal-start/goal-end commands are forwarded by BridgeHost
    generically, /disconnect clears the handshake so the probe
    fails fast, the observation consumer + pinned tab + active-tab
    fallback shape is what request_observation/send_act_command
    speak;
  * grant_site (M2 handoff): a confirmed browser grant stores
    under the Mac app-data home; an unconfirmed one stores
    nothing (C-M14); an unusable/denylisted host fails before
    the browser is asked;
  * doctor: host not registered -> WARN "host not registered"
    with the restart-to-re-register fix, never FAIL; Chrome
    absent -> WARN, never FAIL (check_real_chrome, re-pinned
    here); the CDP profile dir is still the macOS one on darwin
    and Playwright still drives the installed Chrome via
    channel="chrome".
"""

import importlib.util
import io
import json
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.browser import extension_ids  # noqa: E402
from core.browser import extension_route as route  # noqa: E402
from core.browser import install_register as reg  # noqa: E402
from core.browser import site_grants  # noqa: E402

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


def _stop_channel():
    channel = route.get_channel()
    if channel is not None:
        try:
            channel.stop()
        except Exception:  # noqa: BLE001 — best-effort teardown
            pass
    route.reset_for_tests()


# -- 1: the extension id still matches the current extension --------

class TestCurrentExtensionId:
    def test_dev_id_still_derives_from_current_manifest_key(self):
        assert extension_ids.dev_extension_id() == DEV_ID
        assert extension_ids.is_valid_chrome_extension_id(DEV_ID)

    def test_store_config_still_has_no_chrome_or_edge_id(self):
        # The stores have not published yet, so the dev id is
        # still what ships in the Mac manifest — if a store id
        # ever lands, this test names the change instead of
        # silently re-deriving the manifest origins.
        ids = extension_ids.load_store_ids()
        assert ids["chrome"] is None
        assert ids["edge"] is None
        assert ids["firefox"] == FIREFOX_ID

    def test_resolve_still_gives_dev_id_for_chrome_and_edge(self):
        ids = extension_ids.resolve_extension_ids()
        assert ids["chrome"] == DEV_ID
        assert ids["edge"] == DEV_ID
        assert ids["firefox"] == FIREFOX_ID

    def test_manifest_still_carries_native_messaging(self):
        manifest = json.loads(
            (ROOT / "browser_extension" / "manifest.json")
            .read_text(encoding="utf-8"))
        assert manifest["manifest_version"] == 3
        assert "nativeMessaging" in manifest["permissions"]
        assert manifest["background"]["service_worker"] == "background.js"


# -- 2: the new Tier 5 kinds flow through the Mac host ---------------

class TestNewProtocolKinds:
    def test_dispatch_forwards_goal_start_and_goal_end(self):
        """BridgeHost._dispatch_command forwards the C-H9 kinds
        generically — the host never interprets them, so the Mac
        host speaks the new goal lifecycle with no host change."""
        import io as _io
        from core.browser.bridge_host import BridgeHost, read_message
        host = BridgeHost()
        out = _io.BytesIO()
        host._stdout = out
        host._dispatch_command({"v": 1, "kind": "goal-start"})
        host._dispatch_command({"v": 1, "kind": "goal-end"})
        out.seek(0)
        assert read_message(out) == {"v": 1, "kind": "goal-start"}
        assert read_message(out) == {"v": 1, "kind": "goal-end"}

    def test_begin_and_end_browser_goal_queue_the_kinds(self, mac_home):
        channel, ok, _msg = route.ensure_channel()
        assert ok
        try:
            record = route.begin_browser_goal()
            assert record is not None
            assert record["state"] == "running"
            assert {"v": 1, "kind": "goal-start"} in channel._commands
            assert route.end_browser_goal() is True
            assert channel.get_goal() is None
            # set_goal(None) drains the queued goal-start, then
            # goal-end is queued — it is the only command left.
            assert channel._commands == [{"v": 1, "kind": "goal-end"}]
        finally:
            _stop_channel()

    def test_disconnect_clears_handshake_so_probe_fails_fast(
            self, mac_home):
        """C-H9: POST /disconnect clears last_handshake_at; the
        probe then reports the route dead instead of trusting a
        stale handshake for the next act's 30 s timeout."""
        channel, ok, _msg = route.ensure_channel()
        assert ok
        try:
            channel._note_handshake("mac-host")
            assert route.extension_probe()[0] is True
            from core.browser.browser_host_channel import rendezvous_path
            client_target = rendezvous_path()
            import json as _json
            rendezvous = _json.loads(
                client_target.read_text(encoding="utf-8"))
            from core.browser.bridge_host import ChannelClient
            client = ChannelClient(rendezvous)
            status, payload = client.post_disconnect("mac-host")
            assert status == 200
            assert payload.get("disconnected") is True
            assert channel.last_handshake_at is None
            available, reason = route.extension_probe()
            assert available is False
            assert "has not connected yet" in reason
        finally:
            _stop_channel()

    def test_observation_consumer_round_trip(self):
        """C-H8: the channel stores the whole observation body;
        request_observation's waiter reads it back by pass id."""
        from core.browser.browser_host_channel import BrowserHostChannel
        channel = BrowserHostChannel()
        obs = {"v": 1, "observation_pass_id": "obs-1",
               "observations": [{"frames": []}]}
        channel.store_observation(obs)
        assert channel.wait_for_observation(
            pass_id="obs-1", timeout=0.5) == obs
        assert channel.wait_for_observation(
            pass_id="obs-other", timeout=0.2) is None
        assert channel.get_latest_observation() == obs

    def test_observe_command_has_no_target_without_a_pinned_tab(
            self, mac_home):
        """C-H8: the first observe carries no tab — background.js
        falls back to the active tab and reports its id, which
        pins the next acts. A pinned tab rides as target.tabId."""
        channel, ok, _msg = route.ensure_channel()
        assert ok
        seen = []
        real_queue = channel.queue_command

        def _record(cmd):
            seen.append(dict(cmd))
            return real_queue(cmd)

        channel.queue_command = _record
        try:
            route.set_pinned_tab_id(None)
            obs, err = route.request_observation(timeout=0.2)
            assert obs is None
            assert "did not answer" in (err or "")
            observe = [c for c in seen if c.get("kind") == "observe"]
            assert len(observe) == 1
            assert "target" not in observe[0]
            assert observe[0]["observation_pass_id"].startswith("obs-")
            # With a pinned tab the observe names it.
            seen.clear()
            route.set_pinned_tab_id(123)
            obs, err = route.request_observation(timeout=0.2)
            assert obs is None
            observe = [c for c in seen if c.get("kind") == "observe"]
            assert len(observe) == 1
            assert observe[0]["target"] == {"tabId": 123}
        finally:
            channel.queue_command = real_queue
            _stop_channel()

    def test_pinned_tab_rides_on_act_commands(self, mac_home):
        """C-M4: every act carries the pinned tab, so it cannot
        land on a tab the user switched to between observe and
        act. A string target (request-permission's host) stays
        intact; the tab rides top-level as tabId instead."""
        channel, ok, _msg = route.ensure_channel()
        assert ok
        try:
            route.set_pinned_tab_id(42)
            captured = {}
            real_qac = channel.queue_act_command

            def _record(cmd):
                cid = real_qac(cmd)
                captured["cmd"] = dict(cmd)
                captured["id"] = cid
                return cid

            channel.queue_act_command = _record

            def _answer():
                for _ in range(200):
                    if "id" in captured:
                        channel.store_act_result(
                            captured["id"],
                            {"ok": True, "status": "clicked"})
                        return
                    time.sleep(0.02)

            try:
                threading.Thread(target=_answer, daemon=True).start()
                result = route.send_act_command(
                    {"action": "click", "target": {"ref": "el-0-1"}},
                    timeout=5.0)
                assert result == {"ok": True, "status": "clicked"}
                assert captured["cmd"]["target"]["tabId"] == 42
                assert captured["cmd"]["target"]["ref"] == "el-0-1"
                # String target: tab rides top-level.
                captured.clear()
                threading.Thread(target=_answer, daemon=True).start()
                result = route.send_act_command(
                    {"action": "request-permission",
                     "target": "example.com"},
                    timeout=5.0)
                assert result == {"ok": True, "status": "clicked"}
                assert captured["cmd"]["target"] == "example.com"
                assert captured["cmd"]["tabId"] == 42
            finally:
                channel.queue_act_command = real_qac
        finally:
            _stop_channel()


# -- 3: grant_site host re-check (M2 handoff) -------------------------

class TestGrantSiteAgainstMacHost:
    def test_confirmed_grant_stores_under_mac_app_data(
            self, mac_home, monkeypatch):
        monkeypatch.setattr(
            route, "send_act_command",
            lambda command, timeout=10.0: {
                "ok": True, "origin": "https://example.com"})
        grants = route.request_site_grant("https://example.com/page")
        assert "example.com" in grants
        assert site_grants.is_granted("example.com") is True
        assert site_grants.grants_path() == (
            _app_support(mac_home) / "VYUK" / "browser_site_grants.json")
        assert site_grants.grants_path().exists()

    def test_unconfirmed_grant_stores_nothing(
            self, mac_home, monkeypatch):
        """C-M14: the extension said no (or could not be
        reached) — nothing is stored, so site_scope never says
        "full" while the extension refuses every act."""
        monkeypatch.setattr(
            route, "send_act_command",
            lambda command, timeout=10.0: {"ok": False,
                                           "error": "denied"})
        grants = route.request_site_grant("example.com")
        assert grants == {}
        assert site_grants.is_granted("example.com") is False
        assert not site_grants.grants_path().exists()

    def test_unusable_host_fails_before_the_browser_is_asked(
            self, mac_home, monkeypatch):
        called = []

        def _boom(command, timeout=10.0):
            called.append(command)
            raise AssertionError("browser must not be asked")

        monkeypatch.setattr(route, "send_act_command", _boom)
        with pytest.raises(ValueError):
            route.request_site_grant("")
        assert called == []

    def test_denylisted_host_fails_before_the_browser_is_asked(
            self, mac_home, monkeypatch):
        from core.browser import denylist
        denylist.add_domain("example-bank.com")
        called = []

        def _boom(command, timeout=10.0):
            called.append(command)
            raise AssertionError("browser must not be asked")

        monkeypatch.setattr(route, "send_act_command", _boom)
        with pytest.raises(ValueError, match="denylist"):
            route.request_site_grant("https://example-bank.com/login")
        assert called == []
        assert site_grants.is_granted("example-bank.com") is False


# -- 4: CDP paths after the browser-automation refactors -------------

class TestCdpPathsStillMac:
    def test_default_chrome_profile_dir_is_the_mac_one(
            self, mac_home, monkeypatch):
        from core.desktop import browser_cdp
        monkeypatch.setattr(sys, "platform", "darwin")
        assert browser_cdp._default_chrome_profile_dir() == (
            _app_support(mac_home) / "Google" / "Chrome")

    def test_playwright_channel_still_chrome(self):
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

    def test_launch_argv_with_mac_exe(self):
        from core.desktop.browser_cdp import _launch_argv
        exe = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
        argv = _launch_argv(exe, 9222, "/tmp/vyuk-debug-profile")
        assert argv == [exe, "--remote-debugging-port=9222",
                        "--user-data-dir=/tmp/vyuk-debug-profile"]


# -- 5: doctor reports the Mac browser state honestly -----------------

def _load_doctor():
    spec = importlib.util.spec_from_file_location(
        "doctor_under_test_m5", ROOT / "doctor.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_check(doctor, fn, *args, **kwargs):
    doctor._counts = {"PASS": 0, "WARN": 0, "FAIL": 0}
    doctor._check_outcomes = {}
    doctor._CURRENT_CHECK_NAME = fn.__name__
    buf = io.StringIO()
    import contextlib
    with contextlib.redirect_stdout(buf):
        fn(*args, **kwargs)
    return dict(doctor._counts), buf.getvalue(), dict(doctor._check_outcomes)


class TestDoctorBrowserHost:
    def test_unregistered_darwin_warns_with_re_register_fix(
            self, mac_home):
        doctor = _load_doctor()
        counts, out, outcomes = _run_check(
            doctor, doctor.check_browser_host, platform="darwin")
        assert counts["FAIL"] == 0
        assert counts["WARN"] == 1
        assert "host not registered" in out
        assert "restart VYUK" in out  # the re-register action
        assert outcomes.get("check_browser_host") == "WARN"

    def test_registered_darwin_passes(self, mac_home):
        ok, message = reg.register_browser_host(
            python_path="/usr/bin/python3")
        assert ok, message
        doctor = _load_doctor()
        counts, out, outcomes = _run_check(
            doctor, doctor.check_browser_host, platform="darwin")
        assert counts["FAIL"] == 0
        assert counts["PASS"] == 1
        assert "host registered" in out
        assert DEV_ID in out
        assert outcomes.get("check_browser_host") == "PASS"

    def test_empty_origins_count_as_unregistered(self, mac_home):
        """C-H6: a manifest with allowed_origins [] accepts no
        extension, so the doctor must not call it registered."""
        base = _app_support(mac_home)
        for browser in ("Google/Chrome", "Microsoft Edge"):
            d = base / browser / "NativeMessagingHosts"
            d.mkdir(parents=True)
            (d / "com.vyuk.browser_host.json").write_text(json.dumps(
                {"name": "com.vyuk.browser_host", "path": "/x/host",
                 "type": "stdio", "allowed_origins": []}))
        cfg = base / "VYUK"
        cfg.mkdir(parents=True)
        (cfg / "browser_host.json").write_text(json.dumps(
            {"python_path": "/usr/bin/python3"}))
        doctor = _load_doctor()
        counts, out, _ = _run_check(
            doctor, doctor.check_browser_host, platform="darwin")
        assert counts["FAIL"] == 0
        assert counts["WARN"] == 1
        assert "host not registered" in out

    def test_linux_reports_not_applicable(self):
        doctor = _load_doctor()
        counts, out, _ = _run_check(
            doctor, doctor.check_browser_host, platform="linux")
        assert counts["FAIL"] == 0
        assert counts["PASS"] == 1
        assert "not applicable on linux" in out

    def test_real_chrome_darwin_never_fails(self):
        doctor = _load_doctor()
        counts, out, _ = _run_check(
            doctor, doctor.check_real_chrome, platform="darwin")
        assert counts["FAIL"] == 0
        assert "Real Chrome (CDP)" in out
