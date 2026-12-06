"""Wave 4c voice-path proofs (wiring-fix plan §3, rows W-68/W-69/W-72/W-74).

Every voice test drives the real funnel (tools.execute), the way a
voice command does: no handler is called directly. The only fakes
are the seams the production code already owns (the Google token
loader + transport for W-68, the update feed's key + URL for W-72)
— the voice path itself is real, including the funnel dispatch.

Row map:
  W-68  "Is Google connected?" — the LIVE answer
        (google_connection_status): revoked token -> "No —
        reconnect"; live token -> "Yes"; no token -> "No".
  W-69  revoke timeout is 10 s, as a named constant
        (GOOGLE_REVOKE_TIMEOUT_S), used by disconnect().
  W-72  update check against a signed feed
        (check_for_updates): signed newer build -> trusted and
        offered; tampered bytes -> untrusted, refused; current
        version -> up to date.
  W-74  voice setup mode (flag + driver): the --voice-setup flag
        and VYUK_VOICE_SETUP env var, the VoiceSetupDriver's
        full run (yes -> cloud -> done -> yes -> task), repeat /
        back / skip / stop, "no" on interaction staying put,
        and the production wiring (main.py dispatch, .iss [Run]
        flag, onboarding branch, transcript routing).

Rows with no voice proof (W-67, W-71, W-73) are not tested
here: W-67 closes on the scope audit document, W-71 on the
D-71 decision record, W-73 on the slim spec + .iss guards.
"""

import base64
import inspect
import json
import os
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import core.confirm_gate as confirm_gate
import core.google_services_token as _token
from core.funnel.tools_handlers import reset_tool_budget
from core.funnel.tools_registry import tools
from core.setup_voice import STAGES, VoiceSetupDriver, voice_setup_requested

REPO_ROOT = Path(__file__).resolve().parent.parent


def setUpModule():  # noqa: N802 -- unittest module hook
    # Merge to main #3 (2026-12-06): the funnel's tool-call safety
    # budget (120 calls / 60 s) is process-global. Without a
    # per-module reset, this file's calls add to the previous files'
    # when several voice test files run in one pytest process, and
    # the brake refuses later calls. Same pattern as the gate file
    # and test_wiring_wave3a_proof_chains.py.
    reset_tool_budget()


def tearDownModule():  # noqa: N802 -- unittest module hook
    reset_tool_budget()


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


class _FakeCreds:
    token = "ya29.fake-access-token"
    expired = False
    refresh_token = "1//fake-refresh-token"


class _FakeResp:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _stub_google(token_text=None, urlopen=None):
    """Patch the two seams the probe owns: the token loader and
    the transport. Returns the patcher context to exit."""
    patches = []
    if token_text is not None:
        patches.append(mock.patch.object(
            _token, "_read_token_text", lambda name: token_text))
        patches.append(mock.patch.object(
            _token, "_load_credentials_detailed",
            lambda name: (_FakeCreds(), "ok", None)))
    if urlopen is not None:
        patches.append(mock.patch.object(
            urllib.request, "urlopen", urlopen))
    for patch in patches:
        patch.start()
    _token._LIVE_PROBE_CACHE.clear()
    return patches


def _unstub(patches):
    for patch in reversed(patches):
        patch.stop()
    _token._LIVE_PROBE_CACHE.clear()


def _http_error(url, code):
    def _raise(req, timeout=10):
        raise urllib.error.HTTPError(url, code, "error", {}, None)
    return _raise


class TestW68GoogleConnectionStatus(unittest.TestCase):
    """W-68: the live "Is Google connected?" through the funnel."""

    _TOKEN = ('{"access_token": "ya29.fake", '
              '"refresh_token": "1//fake"}')

    def test_w68_revoked_token_answers_no_reconnect(self):
        patches = _stub_google(
            self._TOKEN, _http_error("https://gmail.googleapis.com/", 401))
        try:
            answer = _result(_call("google_connection_status", {}))
        finally:
            _unstub(patches)
        self.assertTrue(answer.startswith("No —"),
                        answer)
        self.assertIn("reconnect", answer)
        self.assertNotIn("Connected", answer.split("—")[0])

    def test_w68_live_token_answers_yes(self):
        patches = _stub_google(
            self._TOKEN, lambda req, timeout=10: _FakeResp())
        try:
            answer = _result(_call("google_connection_status", {}))
        finally:
            _unstub(patches)
        self.assertTrue(answer.startswith("Yes —"), answer)

    def test_w68_no_token_answers_no(self):
        patch = mock.patch.object(
            _token, "_read_token_text", lambda name: None)
        patch.start()
        _token._LIVE_PROBE_CACHE.clear()
        try:
            answer = _result(_call("google_connection_status", {}))
        finally:
            patch.stop()
            _token._LIVE_PROBE_CACHE.clear()
        self.assertTrue(answer.startswith("No —"), answer)
        self.assertIn("isn't connected", answer)

    def test_w68_unknown_probe_falls_back_to_local_yes(self):
        # A 500 from Google is "unknown", not "revoked": the
        # local token still stands, so the answer is Yes.
        patches = _stub_google(
            self._TOKEN, _http_error("https://gmail.googleapis.com/", 500))
        try:
            answer = _result(_call("google_connection_status", {}))
        finally:
            _unstub(patches)
        self.assertTrue(answer.startswith("Yes —"), answer)

    def test_w68_403_is_still_connected(self):
        # A live token with a missing scope: Google knows the
        # token, the permission is the problem — still Yes.
        patches = _stub_google(
            self._TOKEN, _http_error("https://gmail.googleapis.com/", 403))
        try:
            answer = _result(_call("google_connection_status", {}))
        finally:
            _unstub(patches)
        self.assertTrue(answer.startswith("Yes —"), answer)


class TestW69RevokeTimeout(unittest.TestCase):
    """W-69: the revoke timeout is 10 s, named, and used."""

    def test_w69_timeout_is_ten_seconds(self):
        self.assertEqual(_token.GOOGLE_REVOKE_TIMEOUT_S, 10)

    def test_w69_disconnect_uses_the_named_timeout(self):
        source = inspect.getsource(_token.disconnect)
        self.assertIn("timeout=GOOGLE_REVOKE_TIMEOUT_S", source)
        self.assertNotIn("timeout=3", source)


class TestW72UpdateCheck(unittest.TestCase):
    """W-72: the update check against a signed feed, through the
    funnel. A loopback server serves updates.json + its detached
    .sig, signed with a test seed; the pinned key and the feed
    URL are monkeypatched to the test values. No production key
    is involved anywhere."""

    _SEED = bytes(range(32))

    def setUp(self):
        from core import skill_signing as _signing
        from core.health import updater_check as _check
        from core.health import updater_policy as _policy
        from core.health import updater_verify as _verify

        self._pub = _signing.public_key_from_seed(self._SEED)
        self._feed = {
            "version": "6.4.0",
            "url": "https://example.invalid/vyuk-6.4.0.zip",
            "sha256": "0" * 64,
            "notes": "Test release 6.4.0.",
        }
        self._server = _FeedServer(self._feed, self._SEED)
        self._server.start()
        self._patches = [
            mock.patch.object(
                _verify, "PINNED_UPDATE_PUBLIC_KEY", self._pub),
            mock.patch.object(
                _check, "_configured_feed_url",
                lambda: self._server.url),
            # The rollout decision needs an install id; the real
            # one writes to the repo data dir — a fixed test id
            # keeps the test hermetic.
            mock.patch.object(
                _policy, "install_id", lambda data_dir=None: "ab" * 16),
            mock.patch.object(
                _policy, "opted_in_cohorts", lambda data_dir=None: []),
            # The check records one egress-ledger entry; the real
            # ledger writes to the data dir — no-op it here.
            mock.patch("core.record_family.record_egress",
                       lambda *a, **k: None),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self._patches):
            patch.stop()
        self._server.stop()

    def test_w72_signed_feed_is_trusted_and_offered(self):
        answer = _result(_call("check_for_updates", {}))
        self.assertIn("6.4.0", answer)
        self.assertTrue(answer.startswith("Yes —"), answer)

    def test_w72_tampered_feed_is_untrusted(self):
        # Same signature, different bytes: the feed was tampered
        # after signing — the .sig no longer matches the manifest.
        self._server.serve_tampered(
            {**self._feed, "version": "6.4.1"})
        answer = _result(_call("check_for_updates", {}))
        self.assertIn("couldn't trust", answer)
        self.assertNotIn("6.4.1", answer)

    def test_w72_current_version_is_up_to_date(self):
        from core.version import VERSION
        self._server.serve_manifest({**self._feed, "version": VERSION})
        answer = _result(_call("check_for_updates", {}))
        self.assertIn("up to date", answer)

    def test_w72_missing_signature_is_untrusted(self):
        self._server.serve_manifest(self._feed, sign=False)
        answer = _result(_call("check_for_updates", {}))
        self.assertIn("couldn't trust", answer)


class _FeedServer:
    """A loopback feed: updates.json + updates.json.sig. The
    served bytes and the signature are fixed when a manifest is
    served — a later serve_tampered() changes the bytes WITHOUT
    re-signing, which is what "tampered" means."""

    def __init__(self, manifest, seed):
        from core import skill_signing as _signing

        self._signing = _signing
        self._seed = seed
        self._httpd = None
        self.url = ""
        self.serve_manifest(manifest)

    def _raw_for(self, manifest):
        return json.dumps(manifest, sort_keys=True).encode("utf-8")

    def serve_manifest(self, manifest, sign=True):
        self._raw = self._raw_for(manifest)
        self._sig = (self._signing.sign_message(self._seed, self._raw)
                     if sign else None)

    def serve_tampered(self, manifest):
        # New bytes, OLD signature: the signature no longer
        # matches the manifest, so verification must fail.
        self._raw = self._raw_for(manifest)

    def start(self):
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == "/updates.json":
                    self._send(200, server._raw)
                elif self.path == "/updates.json.sig":
                    if server._sig is None:
                        self._send(404, b"")
                        return
                    # The verifier base64-decodes the .sig body.
                    self._send(200, base64.b64encode(server._sig))
                else:
                    self._send(404, b"")

            def _send(self, code, body):
                self.send_response(code)
                self.send_header("Content-Type",
                                 "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = self._httpd.server_address[1]
        self.url = f"http://127.0.0.1:{port}/updates.json"
        threading.Thread(target=self._httpd.serve_forever,
                         daemon=True).start()

    def stop(self):
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()


class TestW74VoiceSetup(unittest.TestCase):
    """W-74: the voice setup mode — flag, driver, wiring."""

    def test_w74_flag_and_env(self):
        self.assertTrue(voice_setup_requested(
            ["vyuk.exe", "--voice-setup"], {}))
        self.assertTrue(voice_setup_requested(
            ["vyuk.exe"], {"VYUK_VOICE_SETUP": "1"}))
        self.assertFalse(voice_setup_requested(["vyuk.exe"], {}))
        self.assertFalse(voice_setup_requested(
            ["vyuk.exe"], {"VYUK_VOICE_SETUP": "0"}))

    def test_w74_main_translates_flag_to_env(self):
        source = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn('"--voice-setup" in sys.argv', source)
        self.assertIn('os.environ["VYUK_VOICE_SETUP"] = "1"', source)

    def test_w74_iss_run_entry_launches_voice_setup(self):
        text = (REPO_ROOT / "installer" / "vyuk.iss").read_text(
            encoding="utf-8")
        self.assertIn('Parameters: "--voice-setup"', text)

    def test_w74_onboarding_starts_the_driver(self):
        # Wave 4e (W-23) rewrote the branch: the first launch reaches
        # the driver through first_launch_voice_setup (voice requested
        # OR a fresh install that never started), not a bare
        # `if _voice_requested():` — the 4c shape is subsumed.
        text = (REPO_ROOT / "gui" / "window_shell_onboarding.py").read_text(
            encoding="utf-8")
        self.assertIn("def start_voice_setup(self, dlg):", text)
        self.assertIn("voice_setup_requested as _voice_requested", text)
        self.assertIn("first_launch_voice_setup as _first_voice", text)
        self.assertIn("voice_requested=_voice_requested()", text)
        self.assertIn("self.start_voice_setup(dlg)", text)


    def test_w74_transcript_routes_to_driver(self):
        text = (REPO_ROOT / "gui" / "window_session_learning.py").read_text(
            encoding="utf-8")
        self.assertIn("_voice_setup_driver", text)
        self.assertIn("driver.answer(text", text)

    def _driver(self, cloud=False):
        spoken, shown, finished = [], [], []
        driver = VoiceSetupDriver(
            speak=spoken.append, show_stage=shown.append,
            on_finish=finished.append,
            on_cloud=(lambda: None) if cloud else None)
        return driver, spoken, shown, finished

    def test_w74_full_run_by_voice(self):
        driver, spoken, shown, finished = self._driver(cloud=True)
        driver.start()
        self.assertEqual(driver.stage, "interaction")
        self.assertEqual(shown, ["interaction"])
        driver.answer("yes")
        self.assertEqual(driver.stage, "brain")
        driver.answer("cloud")
        self.assertEqual(driver.waiting, "google_sign_in")
        self.assertIn("browser just opened", spoken[-1])
        driver.answer("done")
        self.assertEqual(driver.stage, "permissions")
        self.assertIsNone(driver.waiting)
        driver.answer("yes")
        self.assertEqual(driver.stage, "first_mission")
        driver.answer("what can i say")
        self.assertIsNone(driver.stage)
        self.assertFalse(driver.active)
        self.assertEqual(finished, [
            {name: "done" for name in STAGES}])

    def test_w74_no_on_interaction_stays_and_offers_help(self):
        driver, spoken, shown, finished = self._driver()
        driver.start()
        driver.answer("no")
        self.assertEqual(driver.stage, "interaction")
        self.assertIn("can't hear me", spoken[-1])
        self.assertEqual(finished, [])

    def test_w74_repeat_back_skip_stop(self):
        driver, spoken, shown, finished = self._driver()
        driver.start()
        driver.answer("repeat that")
        self.assertEqual(driver.stage, "interaction")
        driver.answer("yes")
        driver.answer("go back")
        self.assertEqual(driver.stage, "interaction")
        driver.answer("skip")
        self.assertEqual(driver.stage, "brain")
        self.assertEqual(driver.states["interaction"], "skipped")
        driver.answer("stop setup")
        self.assertIsNone(driver.stage)
        self.assertEqual(len(finished), 1)
        self.assertEqual(finished[0]["brain"], "open")

    def test_w74_unknown_answer_reasks(self):
        driver, spoken, shown, finished = self._driver()
        driver.start()
        before = len(spoken)
        driver.answer("blorp blorp")
        self.assertEqual(driver.stage, "interaction")
        self.assertGreater(len(spoken), before)

    def test_w74_skip_signin_goes_local(self):
        driver, spoken, shown, finished = self._driver(cloud=True)
        driver.start()
        driver.answer("yes")
        driver.answer("cloud")
        driver.answer("skip sign-in")
        self.assertEqual(driver.stage, "permissions")
        self.assertEqual(driver.states["brain"], "skipped")


if __name__ == "__main__":
    unittest.main()
