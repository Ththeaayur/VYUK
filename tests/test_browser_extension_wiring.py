"""Commercial Phase 3 (extension-first): the production wiring.

Pins what Batch 1 left unwired — registration called, channel
started, probe registered, act wiring live — against the real
channel (127.0.0.1, temp APPDATA) and the real click_anywhere
handler, with the extension side stubbed only at the transport
seam (``_extension_send``) or simulated by a fake host thread
that speaks the real /events + /act-result endpoints.

No browser is needed: nothing here opens Chrome, Edge or
Firefox, and nothing touches a store. Windows-only behaviour
(host registration) is asserted through the (False, reason)
shape on this Linux lab, plus a monkeypatched winreg success
path (Tier 5 C-H6: a fake winreg + sys.platform win32 — the
registration itself is still owed a field check on Windows,
see the module docstring in install_register).
"""

import http.client
import io
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TREE = pathlib.Path(__file__).resolve().parent.parent
if str(TREE) not in sys.path:
    sys.path.insert(0, str(TREE))

from core import browser_scope as _scope  # noqa: E402
from core import click_anywhere_tool as _ca  # noqa: E402
from core.browser import browser_host_channel as _channel_mod  # noqa: E402
from core.browser import extension_route as _route  # noqa: E402
from core.browser import install_register as _reg  # noqa: E402
from core.browser import site_grants as _grants  # noqa: E402


class _AppDataMixin(unittest.TestCase):
    """Point APPDATA at a temp dir per test, so the rendezvous
    file, the grants file and the denylist never touch the live
    store. Restore afterwards."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self._old_appdata = os.environ.get("APPDATA")
        os.environ["APPDATA"] = self._tmp.name
        _route.reset_for_tests()
        self._channel = None

    def tearDown(self):
        try:
            if self._channel is not None:
                self._channel.stop()
        except Exception:  # noqa: BLE001 — stop is best-effort
            pass
        _route.reset_for_tests()
        if self._old_appdata is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = self._old_appdata
        self._tmp.cleanup()
        super().tearDown()

    def _start_channel(self):
        channel, ok, message = _route.ensure_channel()
        self.assertTrue(ok, message)
        self._channel = channel
        return channel

    def _handshake(self, channel):
        """Simulate the native host handshaking (the extension
        side): a real HTTP POST /handshake with the rendezvous
        token. Returns the status code."""
        rendezvous = json.loads(
            _channel_mod.rendezvous_path().read_text(encoding="utf-8"))
        conn = http.client.HTTPConnection(
            "127.0.0.1", rendezvous["port"], timeout=5)
        try:
            conn.request("POST", "/handshake",
                         body=json.dumps({
                             "v": 1, "host_id": "test-host",
                             "extension_id": "test-ext",
                             "dpi_awareness": "unknown"}),
                         headers={
                             "X-VYUK-Browser-Token": rendezvous["token"],
                             "Content-Type": "application/json"})
            resp = conn.getresponse()
            resp.read()
            return resp.status
        finally:
            conn.close()

    def _live_extension(self):
        """Channel up + handshake seen + probe registered: the
        route as a real first run leaves it."""
        channel = self._start_channel()
        self.assertEqual(self._handshake(channel), 200)
        self.assertTrue(_route.register_extension_route())
        available, reason = _route.extension_probe()
        self.assertTrue(available, reason)
        return channel


class TestStartupWiring(_AppDataMixin):
    def test_ensure_calls_register_browser_host(self):
        # Registration is called at startup — on this Linux lab
        # it reports Windows-only, honestly, and the channel
        # still starts so the route can be exercised.
        with mock.patch.object(
                _reg, "register_browser_host",
                return_value=(True, "registered (test)")) as registered:
            status = _route.ensure_browser_extension()
        registered.assert_called_once_with()
        self.assertTrue(status["host_registered"])
        self.assertTrue(status["channel_started"])
        self.assertTrue(status["probe_registered"])
        self.assertTrue(status["ready"])
        self.assertIsNotNone(_route.get_channel())
        self._channel = _route.get_channel()

    def test_ensure_reports_windows_only_honestly_on_linux(self):
        status = _route.ensure_browser_extension()
        self.assertFalse(status["host_registered"])
        self.assertIn("Windows-only", status["host_message"])
        # Best-effort: the channel still starts, the probe still
        # registers — the route is only dead for lack of a
        # handshake, not for lack of wiring.
        self.assertTrue(status["channel_started"])
        self.assertTrue(status["probe_registered"])
        self._channel = _route.get_channel()

    def test_channel_start_writes_the_rendezvous_file(self):
        channel = self._start_channel()
        path = _channel_mod.rendezvous_path()
        self.assertTrue(path.exists())
        rendezvous = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(rendezvous["port"], channel.port)
        self.assertEqual(rendezvous["token"], channel.token)
        self.assertEqual(rendezvous["pid"], os.getpid())
        self.assertTrue(rendezvous["token"])

    def test_probe_dead_before_handshake_live_after(self):
        channel = self._start_channel()
        self.assertTrue(_route.register_extension_route())
        available, reason = _route.extension_probe()
        self.assertFalse(available)
        self.assertIn("has not connected yet", reason)
        self.assertEqual(self._handshake(channel), 200)
        available, reason = _route.extension_probe()
        self.assertTrue(available, reason)

    def test_resolve_default_route_picks_extension_when_live(self):
        self._live_extension()
        with mock.patch.object(
                _ca, "_cdp_available",
                return_value=(False, "CDP bypass unavailable (test)")), \
                mock.patch.object(
                    _ca, "_sight_available",
                    return_value=(False, "sight unavailable (test)")):
            route, death = _ca.resolve_default_route()
        self.assertIsNone(death)
        self.assertEqual(route, "extension")

    def test_resolve_default_route_falls_back_when_extension_dead(self):
        # No channel at all: the documented order still falls
        # through to CDP, then sight — the probe is honest, not
        # a guess.
        self.assertTrue(_route.register_extension_route())
        with mock.patch.object(
                _ca, "_cdp_available", return_value=(True, "")), \
                mock.patch.object(
                    _ca, "_sight_available",
                    return_value=(False, "sight unavailable (test)")):
            route, death = _ca.resolve_default_route()
        self.assertIsNone(death)
        self.assertEqual(route, "cdp")


class TestActTransport(_AppDataMixin):
    def test_send_act_command_round_trip_through_real_channel(self):
        # A fake host thread speaks the real endpoints: GET
        # /events (long-poll) receives the queued act, then
        # POST /act-result answers it. Nothing is stubbed on
        # the VYUK side — this is the transport the real
        # extension uses, minus the browser.
        channel = self._start_channel()
        rendezvous = json.loads(
            _channel_mod.rendezvous_path().read_text(encoding="utf-8"))
        token = rendezvous["token"]
        port = rendezvous["port"]
        seen = {}

        def fake_host():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            try:
                conn.request("GET", "/events", headers={
                    "X-VYUK-Browser-Token": token})
                resp = conn.getresponse()
                payload = json.loads(resp.read().decode("utf-8"))
            finally:
                conn.close()
            cmd = payload.get("command") or {}
            seen.update(cmd)
            conn = http.client.HTTPConnection(
                "127.0.0.1", port, timeout=5)
            try:
                conn.request("POST", "/act-result",
                             body=json.dumps({
                                 "v": 1, "command_id": cmd.get("command_id"),
                                 "result": {"ok": True, "status": "clicked",
                                            "report": "Clicked 'Next'."}}),
                             headers={"X-VYUK-Browser-Token": token,
                                      "Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
            finally:
                conn.close()

        thread = threading.Thread(target=fake_host, daemon=True)
        thread.start()
        result = _route.send_act_command(
            {"action": "click", "name": "Next", "by": "dom"}, timeout=10.0)
        thread.join(timeout=10)
        self.assertTrue(result.get("ok"), result)
        self.assertEqual(result.get("status"), "clicked")
        self.assertEqual(seen.get("action"), "click")
        self.assertEqual(seen.get("kind"), "act")
        self.assertTrue(seen.get("command_id"))

    def test_send_act_command_times_out_honestly(self):
        # No host listening: the wait expires and the act fails
        # honestly instead of reading as done.
        self._start_channel()
        result = _route.send_act_command(
            {"action": "click", "name": "Next", "by": "dom"}, timeout=0.2)
        self.assertFalse(result.get("ok"))
        self.assertIn("did not answer", result.get("error", ""))

    def test_bridge_host_forwards_act_to_extension(self):
        # The host's _dispatch_command writes the act onto its
        # stdio stream (framed) for the extension; the answer
        # comes back as a native act-result message.
        from core.browser import bridge_host as _host
        host = _host.BridgeHost()
        stream = io.BytesIO()
        host._stdout = stream
        host._dispatch_command({"v": 1, "kind": "act",
                                "command_id": "c1", "action": "click",
                                "name": "Next"})
        framed = stream.getvalue()
        self.assertTrue(framed)
        message = _host.read_message(io.BytesIO(framed))
        self.assertEqual(message.get("kind"), "act")
        self.assertEqual(message.get("command_id"), "c1")

    def test_bridge_host_relays_act_result_to_channel(self):
        from core.browser import bridge_host as _host
        host = _host.BridgeHost()
        posted = {}

        class _FakeClient:
            def post_act_result(self, payload):
                posted.update(payload)
                return 200, {"v": 1, "stored": True}

        host.client = _FakeClient()
        reply = host.handle_native_message({
            "v": 1, "kind": "act-result", "command_id": "c1",
            "result": {"ok": True, "status": "clicked"}})
        self.assertEqual(reply.get("kind"), "act-result-ack")
        self.assertEqual(posted.get("command_id"), "c1")
        self.assertTrue(posted.get("result", {}).get("ok"))


class TestExtensionAct(_AppDataMixin):
    def _landed(self, status, report):
        return {"ok": True, "status": status, "report": report}

    def test_click_on_live_extension_route_acts(self):
        self._live_extension()
        # The click now scrolls into view first and verifies
        # afterwards (click-anywhere-vision): the stub answers
        # each command in kind, and the two page reads differ,
        # so the verify loop sees the change and does not retry.
        reads = iter(["page before", "page after"])

        def _send(command):
            if command.get("action") == "read":
                return self._landed("read", next(reads))
            if command.get("action") == "scroll":
                return self._landed("scrolled", "Scrolled to it.")
            return self._landed("clicked", "Clicked 'Next'.")

        with mock.patch.object(
                _ca, "_extension_send",
                side_effect=_send) as sent:
            result = _ca.click_anywhere(
                "click", target="Next", name="Next",
                action_class="navigation", route="extension")
        actions = [c[0][0].get("action")
                   for c in sent.call_args_list]
        self.assertEqual(actions, ["scroll", "read", "click", "read"])
        clicks = [c[0][0] for c in sent.call_args_list
                  if c[0][0].get("action") == "click"]
        self.assertEqual(len(clicks), 1)
        descriptor = clicks[0]
        self.assertEqual(descriptor["action"], "click")
        self.assertEqual(descriptor["name"], "Next")
        self.assertTrue(result["ok"])
        self.assertEqual(result["route"], "extension")
        self.assertEqual(result["status"], "clicked")
        self.assertNotEqual(result.get("rule"), "route-act-unwired")

    def test_type_on_live_extension_route_acts(self):
        self._live_extension()
        with mock.patch.object(
                _ca, "_extension_send",
                return_value=self._landed("typed", "Filled 'Email'.")
                ) as sent:
            result = _ca.click_anywhere(
                "type", target="Email", name="Email", text="a@b.c",
                action_class="navigation", route="extension")
        descriptor = sent.call_args[0][0]
        self.assertEqual(descriptor["action"], "type")
        self.assertEqual(descriptor["text"], "a@b.c")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "typed")

    def test_navigate_on_live_extension_route_acts(self):
        # The seed host is pre-granted, so no per-site ask
        # interrupts the navigate.
        self._live_extension()
        with mock.patch.object(
                _ca, "_extension_send",
                return_value=self._landed(
                    "navigated", "Opened https://resobin.gymkhana.iitb.ac.in/.")
                ) as sent:
            result = _ca.click_anywhere(
                "navigate",
                target="https://resobin.gymkhana.iitb.ac.in/",
                action_class="navigation", route="extension")
        descriptor = sent.call_args[0][0]
        self.assertEqual(descriptor["action"], "navigate")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "navigated")

    def test_read_on_live_extension_route_acts(self):
        self._live_extension()
        with mock.patch.object(
                _ca, "_extension_send",
                return_value=self._landed("read", "Title: Example\nBody.")
                ) as sent:
            result = _ca.click_anywhere(
                "read", target="", action_class="read-only",
                route="extension")
        self.assertEqual(sent.call_args[0][0]["action"], "read")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "read")
        self.assertIn("Title: Example", result["report"])

    def test_press_on_live_extension_route_acts(self):
        self._live_extension()
        with mock.patch.object(
                _ca, "_extension_send",
                return_value=self._landed("pressed", "Pressed Escape.")
                ):
            result = _ca.click_anywhere(
                "press", target="", name="", text="Escape",
                action_class="navigation", route="extension")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "pressed")

    def test_default_route_uses_extension_when_live(self):
        self._live_extension()
        with mock.patch.object(
                _ca, "_extension_send",
                return_value=self._landed("clicked", "Clicked 'Next'.")
                ), mock.patch.object(
                    _ca, "_cdp_available",
                    return_value=(True, "")), mock.patch.object(
                        _ca, "_sight_available",
                        return_value=(True, "")):
            result = _ca.click_anywhere(
                "click", target="Next", name="Next",
                action_class="navigation")
        self.assertTrue(result["ok"])
        self.assertEqual(result["route"], "extension")

    def test_extension_act_failure_fails_honestly(self):
        self._live_extension()
        # The scroll lands and the CLICK fails: the failure is
        # the add-on's own words with the click's rule. (A
        # scroll that fails instead is pinned separately, as
        # extension-scroll-failed, in test_click_vision_
        # reliability.py.)

        def _send(command):
            if command.get("action") == "scroll":
                return self._landed("scrolled", "Scrolled to it.")
            if command.get("action") == "read":
                return self._landed("read", "page")
            return {"ok": False,
                    "error": "no element named that on this page"}

        with mock.patch.object(_ca, "_extension_send",
                               side_effect=_send):
            result = _ca.click_anywhere(
                "click", target="Nope", name="Nope",
                action_class="navigation", route="extension")
        self.assertFalse(result["ok"])
        self.assertEqual(result["rule"], "extension-act-failed")
        self.assertIn("no element named that", result["reason"])

    def test_extension_needs_permission_asks_in_plain_words(self):
        self._live_extension()
        with mock.patch.object(
                _ca, "_extension_send",
                return_value={"ok": False,
                              "error": "site permission needed",
                              "needs_permission": "example.com"}):
            result = _ca.click_anywhere(
                "click", target="Next", name="Next",
                action_class="navigation", route="extension")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "ask")
        self.assertIn("Allow VYUK to work on example.com?",
                      result["report"])

    def test_navigate_to_ungranted_site_asks_first(self):
        # No grant, no seed listing: the navigate asks in plain
        # words instead of silently acting — and the transport
        # is never called.
        self._live_extension()
        with mock.patch.object(_ca, "_extension_send") as sent:
            result = _ca.click_anywhere(
                "navigate", target="https://example.com/",
                action_class="navigation", route="extension")
        sent.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "ask")
        self.assertIn("Allow VYUK to work on example.com?",
                      result["report"])

    def test_click_by_mark_still_refuses_honestly(self):
        self._live_extension()
        with mock.patch.object(_ca, "_extension_send") as sent:
            result = _ca.click_anywhere(
                "click", target="Next", name="Next", by="mark",
                action_class="navigation", route="extension")
        sent.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertIn("fresh observation", result["reason"])


class TestSiteGrants(_AppDataMixin):
    def test_grant_round_trip(self):
        self.assertFalse(_grants.is_granted("example.com"))
        _grants.grant_site("https://example.com/login")
        self.assertTrue(_grants.is_granted("example.com"))
        self.assertTrue(_grants.is_granted("www.example.com"))
        self.assertFalse(_grants.is_granted("notexample.com"))
        self.assertIn("example.com", _grants.list_grants())
        _grants.revoke_site("example.com")
        self.assertFalse(_grants.is_granted("example.com"))

    def test_granted_site_is_full_scope(self):
        _grants.grant_site("example.com")
        self.assertEqual(_scope.site_scope("example.com"), "full")
        self.assertTrue(_scope.site_allowed_for_navigation("example.com"))

    def test_seed_hosts_unchanged_and_unlisted_asks(self):
        self.assertEqual(
            _scope.site_scope("resobin.gymkhana.iitb.ac.in"), "full")
        self.assertEqual(
            _scope.site_scope("gymkhana.iitb.ac.in"), "detection-only")
        # Unlisted means "ask per site", never a refusal.
        self.assertIsNone(_scope.site_scope("example.com"))
        self.assertFalse(
            _scope.site_allowed_for_navigation("example.com"))

    def test_denylist_beats_grant(self):
        from core.browser import denylist as _deny
        _deny.add_domain("example.com")
        self.assertFalse(_grants.is_granted("example.com"))
        with self.assertRaises(ValueError):
            _grants.grant_site("example.com")

    def test_grant_prompt_is_plain_words(self):
        prompt = _grants.site_grant_prompt("example.com")
        self.assertIn("Allow VYUK to work on example.com?", prompt)
        self.assertNotIn("permission", prompt.lower())
        self.assertNotIn("origin", prompt.lower())
        self.assertNotIn("host", prompt.lower())


class TestManifestAndPackaging(unittest.TestCase):
    def test_manifest_is_optional_host_model(self):
        manifest = json.loads(
            (TREE / "browser_extension" / "manifest.json"
             ).read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("manifest_version"), 3)
        permissions = manifest.get("permissions") or []
        for needed in ("scripting", "nativeMessaging", "alarms",
                       "storage", "tabs", "activeTab"):
            self.assertIn(needed, permissions)
        self.assertEqual(
            manifest.get("optional_host_permissions"),
            ["https://*/*", "http://*/*"])
        # No required host access at install: no <all_urls>, no
        # two-host allowlist left in the manifest.
        self.assertNotIn("host_permissions", manifest)
        self.assertNotIn("<all_urls>", json.dumps(manifest))

    def test_store_manifests_have_no_dev_key(self):
        store = TREE / "browser_extension" / "store"
        for name in ("manifest.chrome-store.json", "manifest.edge.json",
                     "manifest.firefox.json"):
            manifest = json.loads((store / name).read_text(
                encoding="utf-8"))
            self.assertNotIn("key", manifest, name)
            self.assertIn("tabs", manifest.get("permissions") or [])
            self.assertEqual(
                manifest.get("optional_host_permissions"),
                ["https://*/*", "http://*/*"])
        firefox = json.loads(
            (store / "manifest.firefox.json").read_text(encoding="utf-8"))
        self.assertIn("browser_specific_settings", firefox)
        self.assertIn("gecko", firefox["browser_specific_settings"])
        self.assertIn("data_collection_permissions", firefox)

    def test_build_host_manifest_script(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "build_host_manifest",
            TREE / "browser_extension" / "store" / "build-host-manifest.py")
        _build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_build)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp)
            out = tmp / "com.vyuk.browser_host.json"
            manifest = _build.build_host_manifest(
                chrome_id="a" * 32, edge_id="b" * 32,
                launcher_path="host_launcher.exe", out=out)
            self.assertIn("chrome-extension://" + "a" * 32 + "/",
                          manifest["allowed_origins"])
            self.assertIn("chrome-extension://" + "b" * 32 + "/",
                          manifest["allowed_origins"])
            self.assertTrue(out.exists())
            with self.assertRaises(ValueError):
                _build.build_host_manifest()
            stripped = _build.strip_key(
                TREE / "browser_extension" / "manifest.json",
                tmp / "store-manifest.json")
            self.assertNotIn("key", stripped)
            self.assertEqual(stripped["name"], "VYUK Browser Bridge")

    def test_spec_stages_browser_extension(self):
        spec = (TREE / "installer" / "vyuk.spec").read_text(
            encoding="utf-8")
        self.assertIn('(os.path.join(TREE_DIR, "browser_extension"),\n'
                      '         "browser_extension")', spec)

    def test_iss_ships_extension_and_cleans_up_on_uninstall(self):
        iss = (TREE / "installer" / "vyuk.iss").read_text(
            encoding="utf-8")
        # G7 (run #35, 2026-12-09): the .iss ships browser_extension/*
        # wholesale (recursesubdirs) instead of naming files one by
        # one — the old per-file list silently omitted icons/ and
        # extension_ids.json. The wildcard is the assertion now; the
        # loop below proves the source tree still holds every file
        # the wildcard must carry.
        self.assertIn("browser_extension\\*", iss)
        self.assertIn("recursesubdirs", iss)
        ext_dir = TREE / "browser_extension"
        for shipped in ("manifest.json", "background.js",
                        "observe.js", "act.js", "popup.html",
                        "popup.js", "host_launcher.exe",
                        "extension_ids.json"):
            self.assertTrue((ext_dir / shipped).is_file(), shipped)
        for icon in ("icon16.png", "icon48.png", "icon128.png"):
            self.assertTrue((ext_dir / "icons" / icon).is_file(), icon)
        self.assertNotIn("[Registry]", iss)
        self.assertNotIn("Root: HKCU", iss)
        self.assertNotIn("uninsdeletekey", iss)
        self.assertIn("--register-browser-host", iss)
        self.assertIn("RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,\n"
                      "    'Software\\Google\\Chrome\\"
                      "NativeMessagingHosts\\com.vyuk.browser_host')",
                      iss)
        self.assertIn("RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,\n"
                      "    'Software\\Microsoft\\Edge\\"
                      "NativeMessagingHosts\\com.vyuk.browser_host')",
                      iss)
        self.assertIn("RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,\n"
                      "    'Software\\Mozilla\\"
                      "NativeMessagingHosts\\com.vyuk.browser_host')",
                      iss)
        self.assertIn("RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, "
                      "'Software\\VYUK\\BrowserHost')", iss)

    def test_first_run_copy_is_extension_first(self):
        from core import first_run_asks as _asks
        browser = _asks.ASK_COPY["browser"]
        self.assertNotIn("add-on comes later", browser["direct_line"])
        self.assertNotIn("separate VYUK profile", browser["cost_line"])
        self.assertNotIn("separate VYUK profile", browser["body"])
        self.assertIn("add-on", browser["direct_line"])
        self.assertIn("add-on", browser["cost_line"])


class _FakeWinreg:
    """Minimal winreg stand-in for the H6 registration success
    path: records the keys created and the values set. CreateKey
    returns a context manager (a MagicMock), as the real one
    does."""

    HKEY_CURRENT_USER = "HKCU"
    REG_SZ = 1

    def __init__(self):
        self.created = []
        self.sets = []
        self.key_values = []

    def CreateKey(self, _root, path):
        self.created.append(path)
        key = mock.MagicMock()
        key._path = path
        key.__enter__.return_value = key
        key.__exit__.return_value = False
        return key

    def SetValueEx(self, key, name, _reserved, _kind, value):
        self.sets.append((name, value))
        self.key_values.append((key._path, name, value))


_DEV_ID = "dhijpihjphegakcmkihpofcdlododgdh"


class TestTier5CFixes(_AppDataMixin):
    """Tier 5 Group C fixes, through the real code: H6 (the
    manifest never gets an empty allowed_origins), H7 (the
    frozen exe dispatches to the bridge host), H9 (goal /
    disconnect), H8 (one observe producer to one consumer)."""

    # -- H6 ------------------------------------------------------
    def test_dev_extension_id_derived_from_manifest_key(self):
        from core.browser import extension_ids as _ids

        manifest = json.loads(
            (TREE / "browser_extension" / "manifest.json").read_text(
                encoding="utf-8"))
        derived = _ids.extension_id_from_key(manifest["key"])
        # Pinned: Chromium GenerateId over the dev manifest key.
        self.assertEqual(derived, _DEV_ID)
        self.assertTrue(_ids.is_valid_chrome_extension_id(derived))

    def test_resolve_host_manifest_never_empty_when_id_known(self):
        manifest, origins, _note = _reg.resolve_host_manifest(
            "com.vyuk.browser_host", "/tmp/host_launcher.exe",
            extension_ids={"chrome": _DEV_ID})
        self.assertTrue(origins, manifest)
        self.assertIn(f"chrome-extension://{_DEV_ID}/", origins)

    def test_register_browser_host_writes_origins_with_fake_winreg(self):
        fake = _FakeWinreg()
        with mock.patch.object(sys, "platform", "win32"):
            sys.modules["winreg"] = fake
            try:
                ok, message = _reg.register_browser_host(
                    python_path="/fake/vyuk.exe",
                    launcher_path="/fake/host_launcher.exe",
                    extension_ids={"chrome": _DEV_ID},
                    manifest_dir=self._tmp.name)
            finally:
                sys.modules.pop("winreg", None)
        self.assertTrue(ok, message)
        written = json.loads((
            pathlib.Path(self._tmp.name)
            / "com.vyuk.browser_host.json").read_text(encoding="utf-8"))
        self.assertIn(f"chrome-extension://{_DEV_ID}/",
                      written["allowed_origins"])
        self.assertTrue(any("Chrome" in p for p in fake.created))
        self.assertTrue(any("Edge" in p for p in fake.created))
        values = dict(fake.sets)
        self.assertIn("", values)  # the manifest path value
        self.assertEqual(values.get("PythonPath"), "/fake/vyuk.exe")

    def test_register_browser_host_refuses_when_no_origin_knowable(self):
        fake = _FakeWinreg()
        with mock.patch.object(sys, "platform", "win32"), mock.patch(
                "core.browser.extension_ids.resolve_extension_ids",
                return_value={}):
            sys.modules["winreg"] = fake
            try:
                ok, message = _reg.register_browser_host(
                    python_path="/fake/vyuk.exe",
                    launcher_path="/fake/host_launcher.exe",
                    manifest_dir=self._tmp.name)
            finally:
                sys.modules.pop("winreg", None)
        self.assertFalse(ok)
        self.assertIn("refusing", message)
        self.assertFalse((pathlib.Path(self._tmp.name)
                          / "com.vyuk.browser_host.json").exists())
        self.assertEqual(fake.created, [])  # nothing touched

    # -- H7 ------------------------------------------------------
    def test_main_dispatch_reaches_bridge_host(self):
        import subprocess

        env = dict(os.environ)
        env["APPDATA"] = self._tmp.name
        env["QT_QPA_PLATFORM"] = "offscreen"
        proc = subprocess.run(
            [sys.executable, str(TREE / "main.py"),
             "-m", "core.browser.bridge_host"],
            cwd=str(TREE), env=env, capture_output=True,
            text=True, timeout=60)
        # The bridge host exits 1 with no rendezvous file — and
        # it must get there WITHOUT launching the GUI: a GUI
        # launch would hang (no display) or exit 0.
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        combined = proc.stdout + proc.stderr
        self.assertIn("bridge_host", combined)
        self.assertIn("VYUK not running", combined)

    # -- H9 ------------------------------------------------------
    def test_disconnect_clears_handshake_and_probe_fails_fast(self):
        channel = self._live_extension()
        self.assertIsNotNone(channel.last_handshake_at)
        rendezvous = json.loads(
            _channel_mod.rendezvous_path().read_text(encoding="utf-8"))
        conn = http.client.HTTPConnection(
            "127.0.0.1", rendezvous["port"], timeout=5)
        try:
            conn.request("POST", "/disconnect",
                         body=json.dumps({"v": 1, "host_id": "test-host"}),
                         headers={"X-VYUK-Browser-Token": rendezvous["token"],
                                  "Content-Type": "application/json"})
            resp = conn.getresponse()
            resp.read()
            self.assertEqual(resp.status, 200)
        finally:
            conn.close()
        self.assertIsNone(channel.last_handshake_at)
        available, reason = _route.extension_probe()
        self.assertFalse(available, reason)
        self.assertIn("not connected yet", reason)

    def test_begin_and_end_browser_goal(self):
        channel = self._start_channel()
        self.assertIsNone(channel.get_goal())
        record = _route.begin_browser_goal({"scope": "test"})
        self.assertIsNotNone(record)
        self.assertEqual(channel.get_goal().get("state"), "running")
        self.assertTrue(_route.end_browser_goal())
        self.assertIsNone(channel.get_goal())

    # -- H8 ------------------------------------------------------
    def test_observation_round_trip_through_real_channel(self):
        # A fake host thread speaks the real endpoints: GET
        # /events receives the observe command, POST /observation
        # answers it. The producer is request_observation, the
        # consumer is the channel store + pick_browser's flat
        # list — nothing stubbed on the VYUK side.
        channel = self._live_extension()
        rendezvous = json.loads(
            _channel_mod.rendezvous_path().read_text(encoding="utf-8"))
        token = rendezvous["token"]
        port = rendezvous["port"]
        frame = {"elements": [
            {"ref": "r1", "name": "Next", "centre_x": 100,
             "centre_y": 50, "x": 90, "y": 40, "w": 20, "h": 20},
        ], "frames": []}
        body = {"v": 1, "tabId": 42, "observations": [
            {"url": "https://example.com", "frames": [frame]}]}

        def fake_host():
            conn = http.client.HTTPConnection(
                "127.0.0.1", port, timeout=10)
            try:
                conn.request("GET", "/events", headers={
                    "X-VYUK-Browser-Token": token})
                resp = conn.getresponse()
                payload = json.loads(resp.read().decode("utf-8"))
            finally:
                conn.close()
            cmd = payload.get("command") or {}
            assert cmd.get("kind") == "observe", cmd
            posted = dict(body)
            posted["observation_pass_id"] = cmd.get(
                "observation_pass_id")
            conn = http.client.HTTPConnection(
                "127.0.0.1", port, timeout=5)
            try:
                conn.request("POST", "/observation",
                             body=json.dumps(posted),
                             headers={"X-VYUK-Browser-Token": token,
                                      "Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
                assert resp.status == 200, resp.status
            finally:
                conn.close()

        thread = threading.Thread(target=fake_host, daemon=True)
        thread.start()
        obs, error = _route.request_observation(timeout=10.0)
        thread.join(timeout=10)
        self.assertIsNone(error, error)
        self.assertIsNotNone(obs)
        self.assertEqual(obs.get("tabId"), 42)
        # The observation pins the next acts to this tab.
        self.assertEqual(_route.get_pinned_tab_id(), 42)
        # The channel stored it (the consumer side).
        self.assertEqual(
            channel.get_latest_observation().get("tabId"), 42)
        # pick_browser's flat list reads the frame's elements.
        elements = []
        for record in (obs.get("observations") or []):
            for fr in (record.get("frames") or []):
                elements.extend(_ca._flatten_observation_frame(fr))
        self.assertEqual(len(elements), 1)
        self.assertEqual(elements[0].get("name"), "Next")


class TestBatch4FirefoxAndGoalLifecycle(_AppDataMixin):
    def _register_win32(self, fake, **kwargs):
        kwargs.setdefault("python_path", "/fake/vyuk.exe")
        kwargs.setdefault("launcher_path", "/fake/host_launcher.exe")
        kwargs.setdefault("manifest_dir", self._tmp.name)
        with mock.patch.object(sys, "platform", "win32"):
            sys.modules["winreg"] = fake
            try:
                return _reg.register_browser_host(**kwargs)
            finally:
                sys.modules.pop("winreg", None)

    def test_win32_firefox_host_registered(self):
        fake = _FakeWinreg()
        gecko_id = "vyuk-browser-bridge@ththeaayur.github.io"
        ok, message = self._register_win32(
            fake, extension_ids={"chrome": _DEV_ID,
                                 "firefox": gecko_id})
        self.assertTrue(ok, message)
        mozilla_key = ("Software\\Mozilla\\NativeMessagingHosts\\"
                       "com.vyuk.browser_host")
        self.assertIn(mozilla_key, fake.created)
        firefox_manifest = (pathlib.Path(self._tmp.name)
                            / "com.vyuk.browser_host.firefox.json")
        written = json.loads(firefox_manifest.read_text(encoding="utf-8"))
        self.assertEqual(written["allowed_extensions"], [gecko_id])
        self.assertNotIn("allowed_origins", written)
        self.assertEqual(written["path"], "/fake/host_launcher.exe")
        self.assertEqual(written["type"], "stdio")
        self.assertIn((mozilla_key, "", str(firefox_manifest)),
                      fake.key_values)
        chrome_written = json.loads((
            pathlib.Path(self._tmp.name)
            / "com.vyuk.browser_host.json").read_text(encoding="utf-8"))
        self.assertIn(f"chrome-extension://{_DEV_ID}/",
                      chrome_written["allowed_origins"])
        self.assertFalse(any(
            origin.startswith("moz-extension://")
            for origin in chrome_written["allowed_origins"]))
        ok, message = self._register_win32(
            fake, extension_ids={"chrome": _DEV_ID,
                                 "firefox": gecko_id})
        self.assertTrue(ok, message)
        self.assertEqual(
            json.loads(firefox_manifest.read_text(encoding="utf-8")),
            written)
        iss = (TREE / "installer" / "vyuk.iss").read_text(
            encoding="utf-8")
        self.assertNotIn("[Registry]", iss)
        self.assertNotIn(
            "com.vyuk.browser_host.firefox.json", iss)
        self.assertIn(
            "RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER,\n"
            "    'Software\\Mozilla\\NativeMessagingHosts\\"
            "com.vyuk.browser_host')", iss)

    def test_win32_firefox_only_registration(self):
        fake = _FakeWinreg()
        with mock.patch(
                "core.browser.extension_ids.resolve_extension_ids",
                return_value={"chrome": None, "edge": None,
                              "firefox": "vyuk@example.org"}):
            ok, message = self._register_win32(fake)
        self.assertTrue(ok, message)
        self.assertTrue(any("Mozilla" in path for path in fake.created))
        self.assertFalse(any("Chrome" in path for path in fake.created))
        self.assertFalse(any("Edge" in path for path in fake.created))
        self.assertFalse((pathlib.Path(self._tmp.name)
                          / "com.vyuk.browser_host.json").exists())
        written = json.loads((
            pathlib.Path(self._tmp.name)
            / "com.vyuk.browser_host.firefox.json").read_text(
                encoding="utf-8"))
        self.assertEqual(written["allowed_extensions"],
                         ["vyuk@example.org"])
        self.assertEqual(dict(fake.sets).get("PythonPath"),
                         "/fake/vyuk.exe")

    def test_win32_preserved_allowlists(self):
        manifest_dir = pathlib.Path(self._tmp.name)
        (manifest_dir / "com.vyuk.browser_host.json").write_text(
            json.dumps({"allowed_origins": [
                f"chrome-extension://{_DEV_ID}/",
                "moz-extension://kept@example.org/"]}),
            encoding="utf-8")
        fake = _FakeWinreg()
        with mock.patch(
                "core.browser.extension_ids.resolve_extension_ids",
                return_value={}):
            ok, message = self._register_win32(fake)
        self.assertTrue(ok, message)
        chrome_written = json.loads((
            manifest_dir / "com.vyuk.browser_host.json").read_text(
                encoding="utf-8"))
        self.assertEqual(chrome_written["allowed_origins"],
                         [f"chrome-extension://{_DEV_ID}/"])
        firefox_written = json.loads((
            manifest_dir
            / "com.vyuk.browser_host.firefox.json").read_text(
                encoding="utf-8"))
        self.assertEqual(firefox_written["allowed_extensions"],
                         ["kept@example.org"])
        self.assertTrue(any("Mozilla" in path for path in fake.created))

    def _poll_events_once(self, channel, received):
        rendezvous = json.loads(
            _channel_mod.rendezvous_path().read_text(encoding="utf-8"))
        for _attempt in range(5):
            conn = http.client.HTTPConnection(
                "127.0.0.1", rendezvous["port"], timeout=10)
            try:
                conn.request("GET", "/events", headers={
                    "X-VYUK-Browser-Token": rendezvous["token"]})
                resp = conn.getresponse()
                payload = json.loads(resp.read().decode("utf-8"))
                received.append(payload.get("command"))
            except Exception:
                return
            finally:
                conn.close()
            if received and isinstance(received[-1], dict) and (
                    received[-1].get("kind") == "goal-end"):
                return

    def test_session_end_ends_browser_goal(self):
        channel = self._start_channel()
        self.assertTrue(_route._SESSION_END_REGISTERED)
        record = _route.begin_browser_goal({"scope": "test"})
        self.assertIsNotNone(record)
        received = []
        thread = threading.Thread(
            target=self._poll_events_once,
            args=(channel, received), daemon=True)
        thread.start()
        import time
        time.sleep(0.2)
        self.assertTrue(_route.end_browser_session())
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        kinds = [cmd.get("kind") for cmd in received if cmd]
        self.assertIn("goal-end", kinds)
        self.assertIsNone(channel.get_goal())
        self.assertIsNone(channel.server)

    def test_channel_stop_ends_live_goal(self):
        channel = self._start_channel()
        channel.set_goal({"state": "running"})
        received = []
        thread = threading.Thread(
            target=self._poll_events_once,
            args=(channel, received), daemon=True)
        thread.start()
        import time
        time.sleep(0.2)
        channel.stop()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        kinds = [cmd.get("kind") for cmd in received if cmd]
        self.assertEqual(kinds, ["goal-end"])
        self.assertIsNone(channel.get_goal())

    def test_idle_running_goal_expires(self):
        import time
        now = time.time()
        self.assertEqual(_channel_mod.alarm_clear_decision(
            {"state": "running",
             "last_activity_at": now - 31 * 60}), "clear")
        self.assertEqual(_channel_mod.alarm_clear_decision(
            {"state": "running", "started_at": now - 31 * 60}),
            "clear")
        self.assertEqual(_channel_mod.alarm_clear_decision(
            {"state": "running"}), "keep")
        channel = self._start_channel()
        channel.set_goal({"state": "running",
                          "last_activity_at": now - 31 * 60})
        self.assertEqual(channel.alarm_decision(), "clear")
        self.assertIsNone(channel.get_goal())
        channel.set_goal({"state": "running",
                          "last_activity_at": now - 31 * 60})
        channel.touch_goal()
        self.assertEqual(channel.alarm_decision(), "keep")
        self.assertIsNotNone(channel.get_goal())

    def test_background_persists_goal_active(self):
        background = (TREE / "browser_extension"
                      / "background.js").read_text(encoding="utf-8")
        self.assertIn("chrome.storage.session.set", background)
        self.assertIn("chrome.storage.session.get", background)
        self.assertIn("function setGoalActive(active)", background)
        self.assertIn("function restoreGoalActive(done)", background)
        self.assertGreaterEqual(background.count("setGoalActive(true)"), 3)
        self.assertIn("setGoalActive(false)", background)
        self.assertEqual(background.count("goalActive = true"), 1)
        alarm_handler = background.split(
            "chrome.alarms.onAlarm.addListener", 1)[1]
        self.assertIn("restoreGoalActive", alarm_handler)
        self.assertIn("resumePersistedGoal();", background)
        code = "\n".join(
            line for line in background.splitlines()
            if not line.strip().startswith("//"))
        self.assertNotIn("setTimeout", code)
        self.assertNotIn("setInterval", code)


if __name__ == "__main__":
    unittest.main()
