"""Phase 18 §5b — single OAuth client SPOF: fallback, not a fix.

What this suite proves (code-only, $0):

* An auth-classified status (invalid_grant, unauthenticated,
  unauthorized, a 401/403 with auth wording) is recorded as a
  dead sign-in by the brain proxy's status trampoline — cloud
  inners only, quota checked first (a quota body can contain
  the word "invalid").
* A mid-session auth drop falls back to the local brain exactly
  once, with the plain-words sentence "Google sign-in isn't
  available right now — using the local brain" — not the raw
  error, not an auto-reconnect loop.
* A start-time auth failure (the cloud never connected — the
  dead-client case) falls back too, with the same plain
  sentence. A missing key is NOT an auth failure for this
  rule (MISSING_API_KEY keeps its own reason); a network
  start failure keeps its raw reason.
* The GUI never auto-reconnects a dead OAuth sign-in: the
  auth markers are fatal in _is_fatal_error, so a drop the
  brain did not catch still never burns the reconnect
  episode against a dead client.
* The privacy screen discloses the SPOF: the Gemini row's
  cost cell carries FREE_CLOUD_NOT_GUARANTEED in full.

What this suite does NOT prove (still owed, honestly):

* A real disabled OAuth client, a real revoked token, or a
  real Windows render of the fallback. Fault injection with
  fake inners is the lab seam, following the
  test_commercial_phase4 precedent.
"""

from __future__ import annotations

import asyncio
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.brain.brain import BrainSession
from core.brain import brain_session_core as bsc
from core.brain.brain_session_core import (
    AUTH_FALLBACK_MESSAGE,
    _is_auth_status,
    _is_quota_status,
)
from core import privacy_copy as pc
from core.provider_identity import Engine
from gui.window_widgets_helpers import _is_fatal_error
from tests.test_commercial_phase4 import (
    _FakeCloudInner,
    _FakeLocalInner,
    _QuotaProxyMixin,
)


class AuthClassificationTests(unittest.TestCase):
    def test_auth_markers(self):
        for status in (
                "ERROR: invalid_grant: refresh token revoked",
                "ERROR: UNAUTHENTICATED: Request had invalid credentials",
                "ERROR: 401 Unauthorized",
                "ERROR: Groq rejected that API key (401) — it looks invalid",
                "ERROR: 403 permission denied for this key",
                "ERROR: 403: the caller does not have permission"):
            self.assertTrue(_is_auth_status(status), msg=status)

    def test_non_auth_statuses(self):
        for status in (
                "MISSING_API_KEY",
                "ERROR: network unreachable",
                "ERROR: Timed out reaching Google",
                "ERROR: MODEL_REJECTED: model not supported",
                "ERROR: 429 RESOURCE_EXHAUSTED: quota exceeded",
                "LISTENING",
                "DISCONNECTED",
                ""):
            self.assertFalse(_is_auth_status(status), msg=status)

    def test_quota_checked_before_auth(self):
        # live_client_error_cost's ordering rule, at the
        # status-string level: a quota body can contain the
        # word "invalid", which must not read as a dead key.
        # The trampoline checks quota first; the classifier
        # itself must not claim a quota status either.
        status = "ERROR: 429 RESOURCE_EXHAUSTED: invalid request"
        self.assertTrue(_is_quota_status(status))
        self.assertFalse(_is_auth_status(status))


class AuthForwardTests(unittest.TestCase):
    def _proxy(self, engine):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        proxy = BrainSession()
        proxy._quota_state_path = pathlib.Path(tmp.name) / "b.json"
        proxy._engine = engine
        proxy._inner = _FakeCloudInner()
        proxy.on_status_change = lambda s: None
        return proxy

    def test_forward_status_records_auth_only_for_cloud(self):
        proxy = self._proxy(Engine.GEMINI)
        proxy._forward_status(
            "ERROR: invalid_grant: refresh token revoked")
        self.assertTrue(proxy._auth_failed)
        self.assertFalse(proxy._quota_exhausted)

    def test_forward_status_ignores_auth_from_local_inner(self):
        proxy = self._proxy(Engine.LOCAL)
        proxy._inner = _FakeLocalInner(connected=True)
        proxy._forward_status(
            "ERROR: invalid_grant: refresh token revoked")
        self.assertFalse(proxy._auth_failed)

    def test_forward_status_quota_does_not_set_auth(self):
        proxy = self._proxy(Engine.GEMINI)
        proxy._forward_status("ERROR: LIVE_QUOTA: 429")
        self.assertTrue(proxy._quota_exhausted)
        self.assertFalse(proxy._auth_failed)


class MidSessionAuthFallbackTests(_QuotaProxyMixin):
    def test_auth_drop_falls_back_once(self):
        proxy, _cloud, emitted = self._cloud_proxy_with_drop(
            "ERROR: invalid_grant: refresh token revoked")
        self.assertTrue(proxy._auth_failed)
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        self.assertEqual(local.start_count, 1)
        self.assertEqual(proxy._engine, Engine.LOCAL)
        status = proxy.provider_status()
        self.assertTrue(status["fallback_active"])
        self.assertEqual(status["fallback_reason"], AUTH_FALLBACK_MESSAGE)
        self.assertIn("Google sign-in isn't available right now",
                      status["fallback_reason"])
        fallbacks = [s for s in emitted if s.startswith("FALLBACK:")]
        self.assertEqual(len(fallbacks), 1)
        self.assertIn(AUTH_FALLBACK_MESSAGE, fallbacks[0])
        # A second call is a no-op: one drop, one fallback.
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertEqual(local.start_count, 1)
        self.assertEqual(
            len([s for s in emitted if s.startswith("FALLBACK:")]), 1)

    def test_auth_drop_via_401_status(self):
        proxy, _cloud, _emitted = self._cloud_proxy_with_drop(
            "ERROR: Groq rejected that API key (401) — it looks "
            "invalid or revoked.")
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        self.assertEqual(proxy.provider_status()["fallback_reason"],
                         AUTH_FALLBACK_MESSAGE)

    def test_auth_drop_while_still_connected_is_not_a_drop(self):
        # The inner still reports connected: the session keeps
        # running, no fallback (same rule as the quota leg).
        proxy = self._proxy()
        cloud = _FakeCloudInner()
        proxy._inner = cloud
        proxy.on_status_change = lambda s: None
        proxy._bind(cloud)
        proxy._forward_status("LISTENING")
        proxy._forward_status(
            "ERROR: invalid_grant: refresh token revoked")
        self.assertTrue(proxy._auth_failed)
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertFalse(local.started)
        self.assertEqual(proxy._engine, Engine.GEMINI)


class StartFailureAuthTests(_QuotaProxyMixin):
    def _start_failed_proxy(self, status):
        """Proxy whose cloud inner never connected and whose
        last status is `status` — the dead-client start."""
        proxy = self._proxy()
        cloud = _FakeCloudInner()
        cloud.is_connected = False
        proxy._inner = cloud
        emitted = []
        proxy.on_status_change = emitted.append
        proxy._bind(cloud)
        proxy._forward_status(status)
        self.assertFalse(proxy._saw_connected)
        return proxy, emitted

    def test_auth_start_failure_falls_back_with_plain_sentence(self):
        proxy, emitted = self._start_failed_proxy(
            "ERROR: invalid_grant: refresh token revoked")
        self.assertTrue(proxy._auth_failed)
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        self.assertEqual(proxy._engine, Engine.LOCAL)
        self.assertEqual(proxy.provider_status()["fallback_reason"],
                         AUTH_FALLBACK_MESSAGE)
        fallbacks = [s for s in emitted if s.startswith("FALLBACK:")]
        self.assertEqual(len(fallbacks), 1)
        # The raw error never reaches the user.
        self.assertNotIn("invalid_grant", fallbacks[0])

    def test_missing_key_start_failure_keeps_its_own_reason(self):
        proxy, _emitted = self._start_failed_proxy("MISSING_API_KEY")
        self.assertFalse(proxy._auth_failed)
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        # A missing key is not a dead sign-in: its fix is
        # "add a key", not the SPOF sentence.
        self.assertEqual(proxy.provider_status()["fallback_reason"],
                         "MISSING_API_KEY")

    def test_network_start_failure_keeps_raw_reason(self):
        proxy, _emitted = self._start_failed_proxy(
            "ERROR: Timed out reaching Google")
        self.assertFalse(proxy._auth_failed)
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        self.assertEqual(proxy.provider_status()["fallback_reason"],
                         "Timed out reaching Google")


class FatalAuthTests(unittest.TestCase):
    def test_oauth_markers_are_fatal(self):
        for status in (
                "ERROR: invalid_grant: refresh token revoked",
                "ERROR: UNAUTHENTICATED: bad credentials",
                "ERROR: 401 Unauthorized"):
            self.assertTrue(_is_fatal_error(status), msg=status)

    def test_network_still_retries(self):
        self.assertFalse(
            _is_fatal_error("ERROR: Timed out reaching Google"))
        self.assertFalse(
            _is_fatal_error("ERROR: network unreachable"))


class SpofDisclosureTests(unittest.TestCase):
    def test_gemini_row_carries_spof_sentence(self):
        rows = pc.provider_privacy_rows()
        gemini = next(r for r in rows if r["provider"] == "gemini")
        self.assertIn(pc.FREE_CLOUD_NOT_GUARANTEED, gemini["cost"])
        self.assertIn("not guaranteed", gemini["cost"])

    def test_spof_sentence_is_the_one_sentence(self):
        # The row reuses the constant, never a paraphrase —
        # one sentence, never two that can drift.
        rows = pc.provider_privacy_rows()
        gemini = next(r for r in rows if r["provider"] == "gemini")
        self.assertEqual(
            gemini["cost"].count(pc.FREE_CLOUD_NOT_GUARANTEED), 1)


if __name__ == "__main__":
    unittest.main()
