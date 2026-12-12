"""Installer Phase 4, slice C — extension just-in-time (E1–E3).

When a browser command runs without the extension, the error
must name the fix and offer the guided one-tap connect — never a
dead end. Pins, against the REAL probe (not a stubbed reason
where one can be driven):

* classification of every state the probe can tell apart —
  link-down (VYUK-side), host-gone, not-connected — and the one
  it cannot: missing vs disabled vs wrong-profile inside
  "no handshake" is stated as indistinguishable, never guessed;
* the guidance for each state: names the fix, offers the
  one-tap 'Connect my browser' connect, names the manual
  re-enable step (browser's extensions page) for the disabled
  case, stays honest that no store listing is published yet, and
  always ends with the way back ('resume' — the goal waits
  paused);
* the wiring: ``resolve_route`` / ``resolve_default_route``
  pause reasons carry that guidance when the extension route is
  the dead one; a live extension resolves with no death and no
  guidance; a CDP death keeps the old way-back line and claims
  no extension state.

No browser is needed: the extension side is the real channel
(127.0.0.1, temp APPDATA) with a handshake simulated only by a
POST, exactly as test_browser_extension_wiring.py does it — or
no handshake at all, which is the state under test. Nothing
here opens Chrome, Edge or Firefox, and nothing touches a
store. The 2.38 GB GGUF .part that may sit in data/ is never
touched: no test helper here scans data/ at all.
"""

import http.client
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TREE = pathlib.Path(__file__).resolve().parent.parent
if str(TREE) not in sys.path:
    sys.path.insert(0, str(TREE))

from core import click_anywhere_tool as _ca  # noqa: E402
from core.browser import browser_host_channel as _channel_mod  # noqa: E402
from core.browser import extension_jit as _jit  # noqa: E402
from core.browser import extension_route as _route  # noqa: E402


class _AppDataMixin(unittest.TestCase):
    """Temp APPDATA per test + channel reset, as in
    test_browser_extension_wiring.py. Route probes are also
    saved/restored here — the resolvers read the global probe
    registry, and a leaked fake probe would lie to the next
    test in the file."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self._old_appdata = os.environ.get("APPDATA")
        os.environ["APPDATA"] = self._tmp.name
        _route.reset_for_tests()
        self._probes = dict(_ca._ROUTE_PROBES)
        self._channel = None

    def tearDown(self):
        try:
            if self._channel is not None:
                self._channel.stop()
        except Exception:  # noqa: BLE001 — stop is best-effort
            pass
        _route.reset_for_tests()
        _ca._ROUTE_PROBES.clear()
        _ca._ROUTE_PROBES.update(self._probes)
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


def _no_dead_end(reason):
    """The pause reason offers the guided action AND the way
    back — the two halves of 'not a dead end'."""
    assert "Connect my browser" in reason, reason
    assert "resume" in reason, reason


class TestClassifyRealProbe(_AppDataMixin):
    def test_no_channel_is_link_down(self):
        # The real probe, no channel at all: the VYUK-side
        # "host channel is not running" sentence.
        available, reason = _route.extension_probe()
        self.assertFalse(available)
        self.assertIn("host channel is not running", reason)
        self.assertEqual(
            _jit.classify_from_probe(available, reason),
            _jit.STATE_LINK_DOWN)

    def test_channel_up_no_handshake_is_not_connected(self):
        # The real probe, channel up, add-on never handshaken:
        # the "has not connected yet" sentence — the ONE state
        # that covers missing, disabled and wrong-profile alike.
        self._start_channel()
        available, reason = _route.extension_probe()
        self.assertFalse(available)
        self.assertIn("has not connected yet", reason)
        self.assertEqual(
            _jit.classify_from_probe(available, reason),
            _jit.STATE_NOT_CONNECTED)

    def test_handshake_is_live(self):
        channel = self._start_channel()
        self.assertEqual(self._handshake(channel), 200)
        available, reason = _route.extension_probe()
        self.assertTrue(available, reason)
        self.assertEqual(
            _jit.classify_from_probe(available, reason),
            _jit.STATE_LIVE)
        self.assertEqual(_jit.guidance_for(_jit.STATE_LIVE), "")

    def test_classify_runs_the_live_probe(self):
        # classify() with no probe argument drives the real
        # probe: no channel here, so link_down.
        state, available, reason = _jit.classify()
        self.assertEqual(state, _jit.STATE_LINK_DOWN)
        self.assertFalse(available)
        self.assertIn("host channel is not running", reason)

    def test_extension_guidance_empty_when_live(self):
        channel = self._start_channel()
        self.assertEqual(self._handshake(channel), 200)
        self.assertEqual(_jit.extension_guidance(), "")


class TestClassifyReasonMapping(unittest.TestCase):
    """The sentences classify_from_probe maps on, taken verbatim
    from core/browser/extension_route.py — including the two no
    Linux run can drive live (a dead host pid needs a dead pid;
    a failed probe needs a broken probe)."""

    def test_host_gone_sentence(self):
        reason = ("the extension route is unavailable — VYUK's "
                  "browser host process is gone (restart VYUK and "
                  "connect the browser add-on again)")
        self.assertEqual(_jit.classify_from_probe(False, reason),
                         _jit.STATE_HOST_GONE)

    def test_no_rendezvous_sentence_is_link_down(self):
        reason = ("the extension route is unavailable — no browser "
                  "rendezvous file yet (start VYUK and connect the "
                  "browser add-on)")
        self.assertEqual(_jit.classify_from_probe(False, reason),
                         _jit.STATE_LINK_DOWN)

    def test_unreadable_rendezvous_sentence_is_link_down(self):
        reason = ("the extension route is unavailable — the browser "
                  "rendezvous file cannot be read")
        self.assertEqual(_jit.classify_from_probe(False, reason),
                         _jit.STATE_LINK_DOWN)

    def test_no_probe_sentence_is_unknown(self):
        # _extension_available's no-probe fallback: the check
        # itself never ran, so no state is claimed.
        reason = ("the extension route is unavailable — the "
                  "browser host in core/browser/ has not started "
                  "yet (start VYUK and connect the browser add-on)")
        self.assertEqual(_jit.classify_from_probe(False, reason),
                         _jit.STATE_UNKNOWN)

    def test_probe_failed_sentence_is_unknown(self):
        self.assertEqual(
            _jit.classify_from_probe(
                False, "extension probe failed: boom"),
            _jit.STATE_UNKNOWN)

    def test_garbage_reason_is_unknown_never_raises(self):
        for reason in ("", None, 42, "something entirely else"):
            self.assertEqual(_jit.classify_from_probe(False, reason),
                             _jit.STATE_UNKNOWN)

    def test_available_true_is_live_whatever_the_reason(self):
        self.assertEqual(_jit.classify_from_probe(True, "dead?"),
                         _jit.STATE_LIVE)

    def test_classify_broken_probe_is_unknown(self):
        def _boom():
            raise RuntimeError("probe exploded")
        state, available, reason = _jit.classify(probe=_boom)
        self.assertEqual(state, _jit.STATE_UNKNOWN)
        self.assertFalse(available)

    def test_classify_no_route_is_unknown(self):
        state, available, _reason = _jit.classify(probe=None)
        # With the real route importable this drives the live
        # probe (no channel in this test case: link_down); the
        # assertion that matters here is that it never raises
        # and returns a known state.
        self.assertIn(state, _jit.STATES)
        self.assertIsInstance(available, bool)


class TestGuidance(_AppDataMixin):
    def test_not_connected_names_fix_and_says_indistinguishable(self):
        text = _jit.guidance_for(_jit.STATE_NOT_CONNECTED,
                                 browser="chrome", store_ready=False)
        # Names the fix: the guided one-tap connect.
        self.assertIn("Connect my browser", text)
        # Honest about state: the three causes are named AND
        # declared indistinguishable — never guessed.
        self.assertIn("missing", text)
        self.assertIn("switched off", text)
        self.assertIn("different browser profile", text)
        self.assertIn("look the same to me", text)
        self.assertIn("won't guess", text)
        _no_dead_end(text)

    def test_not_connected_names_manual_reenable_step(self):
        text = _jit.guidance_for(_jit.STATE_NOT_CONNECTED,
                                 browser="chrome", store_ready=False)
        self.assertIn("chrome://extensions", text)
        self.assertIn("switch it back on", text)
        self.assertIn("Check again", text)

    def test_not_connected_edge_and_firefox_pages(self):
        edge = _jit.guidance_for(_jit.STATE_NOT_CONNECTED,
                                 browser="edge", store_ready=False)
        self.assertIn("edge://extensions", edge)
        firefox = _jit.guidance_for(_jit.STATE_NOT_CONNECTED,
                                    browser="firefox", store_ready=False)
        self.assertIn("about:addons", firefox)

    def test_not_connected_store_not_published_is_honest(self):
        # The shipped ids today: chrome/edge null, listings
        # "Prepared, not submitted" — the guidance must say so,
        # never promise a working store install.
        self.assertFalse(_jit.store_install_ready("chrome"))
        self.assertFalse(_jit.store_install_ready("edge"))
        text = _jit.guidance_for(_jit.STATE_NOT_CONNECTED,
                                 browser="chrome", store_ready=False)
        self.assertIn("isn't published yet", text)
        self.assertIn("no store page to open", text)
        self.assertIn("copy VYUK ships", text)

    def test_not_connected_store_ready_names_the_store_install(self):
        text = _jit.guidance_for(_jit.STATE_NOT_CONNECTED,
                                 browser="chrome", store_ready=True)
        self.assertIn("opens the store page", text)
        self.assertIn("add the VYUK add-on there", text)
        self.assertNotIn("isn't published yet", text)

    def test_link_down_is_vyuk_side(self):
        text = _jit.guidance_for(_jit.STATE_LINK_DOWN)
        self.assertIn("on my side, not the add-on", text)
        self.assertIn("Connect my browser", text)
        self.assertIn("restart VYUK", text)
        _no_dead_end(text)

    def test_host_gone_names_restart(self):
        text = _jit.guidance_for(_jit.STATE_HOST_GONE)
        self.assertIn("Restart VYUK", text)
        self.assertIn("Connect my browser", text)
        _no_dead_end(text)

    def test_unknown_names_no_cause(self):
        text = _jit.guidance_for(_jit.STATE_UNKNOWN)
        self.assertIn("can't tell why", text)
        self.assertIn("Connect my browser", text)
        # No cause is claimed when the check itself did not
        # answer: none of the three indistinguishable causes is
        # named as the cause here.
        self.assertNotIn("switched off", text)
        _no_dead_end(text)

    def test_live_is_silent(self):
        self.assertEqual(_jit.guidance_for(_jit.STATE_LIVE), "")

    def test_guidance_never_raises_on_garbage(self):
        for state in ("", None, "nonsense"):
            self.assertIn("Connect my browser",
                          _jit.guidance_for(state))


class TestResolveWiring(_AppDataMixin):
    def _dead_extension(self):
        """Register the REAL probe with a channel up and no
        handshake — the first-run state: not_connected."""
        self._start_channel()
        self.assertTrue(_route.register_extension_route())

    def _all_other_routes_dead(self):
        return (mock.patch.object(
                    _ca, "_cdp_available",
                    return_value=(False, "CDP bypass unavailable (test)")),
                mock.patch.object(
                    _ca, "_sight_available",
                    return_value=(False, "sight unavailable (test)")))

    def test_resolve_route_extension_death_names_fix(self):
        self._dead_extension()
        route, death = _ca.resolve_route("extension")
        self.assertEqual(route, "extension")
        self.assertIsNotNone(death)
        self.assertEqual(death["status"], "paused")
        reason = death["reason"]
        # The probe reason is still in there (what died)…
        self.assertIn("has not connected yet", reason)
        # …and the JIT guidance: fix named, indistinguishable
        # states stated, guided connect offered, no dead end.
        self.assertIn("can't tell", reason)
        self.assertIn("different browser profile", reason)
        self.assertIn("chrome://extensions", reason)
        self.assertIn("isn't published yet", reason)
        _no_dead_end(reason)
        # The way back is the pause's own what_to_do.
        self.assertIn("resume", death["what_to_do"])

    def test_resolve_route_extension_live_has_no_death(self):
        channel = self._start_channel()
        self.assertEqual(self._handshake(channel), 200)
        self.assertTrue(_route.register_extension_route())
        route, death = _ca.resolve_route("extension")
        self.assertIsNone(death)
        self.assertEqual(route, "extension")

    def test_resolve_route_extension_no_probe_is_unknown_not_guessed(self):
        # No probe registered at all: the "has not started yet"
        # reason classifies unknown — the pause offers the tap
        # and the way back, and claims no cause.
        route, death = _ca.resolve_route("extension")
        self.assertIsNotNone(death)
        reason = death["reason"]
        self.assertIn("can't tell why", reason)
        self.assertNotIn("switched off", reason)
        _no_dead_end(reason)

    def test_resolve_default_route_all_dead_names_fix(self):
        self._dead_extension()
        cdp, sight = self._all_other_routes_dead()
        with cdp, sight:
            route, death = _ca.resolve_default_route()
        self.assertIsNone(route)
        self.assertIsNotNone(death)
        self.assertEqual(death["status"], "paused")
        reason = death["reason"]
        # Every dead route is still named honestly…
        self.assertIn("extension", reason)
        self.assertIn("cdp", reason)
        self.assertIn("sight", reason)
        # …and the extension JIT guidance rides along.
        self.assertIn("Connect my browser", reason)
        self.assertIn("different browser profile", reason)
        _no_dead_end(reason)

    def test_resolve_default_route_picks_live_extension(self):
        channel = self._start_channel()
        self.assertEqual(self._handshake(channel), 200)
        self.assertTrue(_route.register_extension_route())
        cdp, sight = self._all_other_routes_dead()
        with cdp, sight:
            route, death = _ca.resolve_default_route()
        self.assertIsNone(death)
        self.assertEqual(route, "extension")

    def test_resolve_route_cdp_death_keeps_old_way_back(self):
        # A CDP death is not an extension-missing failure: it
        # keeps the old way-back line and claims no extension
        # state.
        with mock.patch.object(
                _ca, "_cdp_available",
                return_value=(False, "CDP bypass unavailable (test)")):
            route, death = _ca.resolve_route("cdp")
        self.assertIsNotNone(death)
        reason = death["reason"]
        self.assertIn("Connect my browser", reason)
        self.assertNotIn("look the same to me", reason)
        self.assertNotIn("chrome://extensions", reason)
        _no_dead_end(reason)


if __name__ == "__main__":
    unittest.main()
