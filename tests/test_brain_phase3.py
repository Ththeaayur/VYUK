"""Brain track Phase 3 (2026-12-07) — 429 backoff + three distinct
messages + beta notice.

What this suite proves (code-only, $0, fixtures only — no network,
no real key, no real clock sleeps):

* Slice 3a — a forced 429 (fixture) yields a local reply + a
  jittered, bounded backoff + the pool-empty message (not the
  sign-in or offline message). Sampled delays differ across calls
  (jitter, not a fixed delay) and all lie inside the stated
  bounds (60–300 s). A BYOK provider's 429 backs off but is
  never day-blocked (no block file is written for it).
* Slice 3b — three distinct messages under forced conditions:
  pool-empty is QUOTA_FALLBACK_MESSAGE; an expired sign-in is
  SIGN_IN_EXPIRED verbatim (the live client's sentence, shared
  — never the allowance sentence); a confirmed-offline start
  failure is the one-line offline sentence. A network-looking
  failure with a probe that says "reachable" is NOT named
  offline. The classifier is the one shared function; the GUI
  fallback line renders the same sentences.
* Slice 3c — the beta notice (free-tier prompts may be used to
  improve Google's products) is in the privacy / first-run copy
  (FREE_CLOUD_NOT_GUARANTEED, carried by the Gemini privacy row
  — the same rows the compare_providers voice tool reads).

What this suite does NOT prove (still owed, honestly):

* A live 429 from Google, a real Windows render of the copy, or
  the backoff running against the real Gemini Live session.
* The onboarding allowance hint (gui/onboarding_pages.py:909) is
  NOT extended here: the installer track owns that file (modified
  in the install-phase4 worktree, Phase 3 commit 201b2a3) — the
  3c onboarding part is skipped and flagged, per the file
  discipline rule. The privacy-copy part is done.
* The cap-screen placement of the beta notice is Phase 2 work
  (the cap screen does not exist yet) — recorded as pending.
"""

from __future__ import annotations

import asyncio
import ast
import pathlib
import random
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
    CLOUD_BACKOFF_MAX_SECONDS,
    CLOUD_BACKOFF_MIN_SECONDS,
    QUOTA_FALLBACK_MESSAGE,
    fallback_message_for_kind,
    quota_fallback_message,
)
from core.brain.cloud_failure import (
    OFFLINE_FALLBACK_MESSAGE,
    SIGN_IN_EXPIRED_MESSAGE,
    check_offline,
    classify_cloud_failure,
    tcp_prober,
)
from core import privacy_copy as pc
from core.provider_identity import Engine

TREE = ROOT
GUI = TREE / "gui"


def _gui_source(name):
    return (GUI / name).read_text(encoding="utf-8")


class _FakeInner:
    """Minimal inner session (test_commercial_phase4 shape):
    settable is_connected, conforms to the _bind interface."""

    def __init__(self, connected=True):
        self.is_connected = connected
        self.started = False
        self.start_count = 0
        self.engine = Engine.LOCAL
        self.connected_model = None

    def stop(self):
        self.is_connected = False

    def release_model(self):
        return None

    async def send_text(self, text):
        return None

    async def start(self, audio_manager):
        self.started = True
        self.start_count += 1


class _FakeCloudInner(_FakeInner):
    """A cloud inner whose start() is never driven here — the
    tests drive its statuses through the proxy trampoline
    instead, which is the path the real session takes."""

    def __init__(self):
        super().__init__(connected=True)
        self.engine = Engine.GEMINI


class _FakeLocalInner(_FakeInner):
    """Fallback-target inner: emits statuses through the bound
    trampoline like a real session would."""

    def __init__(self, connected=True, error=None):
        super().__init__(connected=connected)
        self._error = error

    async def start(self, audio_manager):
        self.started = True
        self.start_count += 1
        if self._error is not None:
            self.on_status_change(self._error)
        self.is_connected = self.is_connected


class _FakeClock:
    """Injectable monotonic clock: no test ever sleeps."""

    def __init__(self, now=1000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


class _Phase3ProxyMixin(unittest.TestCase):
    """Fresh proxy per test with the quota state file pointed
    at a tmp dir, a fake clock, and a fixed-delay fake random —
    a quota status must never write into the repo's data/ dir
    and no test must ever sleep or touch the network."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state_path = pathlib.Path(self._tmp.name) / "blocked.json"
        self.clock = _FakeClock()
        self.fixed_delay = 120.0

    def _proxy(self, engine=Engine.GEMINI):
        proxy = BrainSession()
        proxy._quota_state_path = self.state_path
        proxy._requested_provider = "gemini"
        proxy._engine = engine
        proxy._backoff_clock = self.clock
        proxy._backoff_random = lambda lo, hi: self.fixed_delay
        # No network in tests: the offline probe is always fake.
        proxy._offline_probe = lambda: False
        return proxy

    def _cloud_proxy_with_drop(self, status):
        """Proxy whose cloud inner connected, then dropped with
        `status`. Returns (proxy, cloud_inner, emitted)."""
        proxy = self._proxy()
        cloud = _FakeCloudInner()
        proxy._inner = cloud
        emitted = []
        proxy.on_status_change = emitted.append
        proxy._bind(cloud)
        # The session was live: LISTENING through the trampoline.
        proxy._forward_status("LISTENING")
        self.assertTrue(proxy._saw_connected)
        # Then it dropped.
        cloud.is_connected = False
        proxy._forward_status(status)
        return proxy, cloud, emitted

    def _start_failed_proxy(self, status, engine=Engine.GEMINI):
        """Proxy whose cloud inner never connected and whose
        last status is `status` — the failed cloud start."""
        proxy = self._proxy(engine=engine)
        cloud = _FakeCloudInner()
        cloud.engine = engine
        cloud.is_connected = False
        proxy._inner = cloud
        emitted = []
        proxy.on_status_change = emitted.append
        proxy._bind(cloud)
        proxy._forward_status(status)
        self.assertFalse(proxy._saw_connected)
        return proxy, emitted


# ------------------------------------------------------------------ classification

class TestClassifyCloudFailure(unittest.TestCase):
    def test_quota_statuses(self):
        for status in (
                "ERROR: LIVE_QUOTA: Google refused the voice models",
                "ERROR: 429 Too Many Requests",
                "ERROR: 429: RESOURCE_EXHAUSTED: quota exceeded",
                "ERROR: resource_exhausted: Quota exceeded",
                "ERROR: rate limit exceeded for this project",
                "ERROR: too many requests — slow down"):
            self.assertEqual(classify_cloud_failure(status), "quota",
                             msg=status)

    def test_sign_in_expired_status(self):
        status = ("SIGN_IN_EXPIRED: Your Google sign-in has expired "
                  "or was revoked — sign in again in Settings.")
        self.assertEqual(classify_cloud_failure(status),
                         "sign_in_expired")

    def test_auth_statuses(self):
        for status in (
                "ERROR: invalid_grant: refresh token revoked",
                "ERROR: UNAUTHENTICATED: Request had invalid credentials",
                "ERROR: 401 Unauthorized",
                "ERROR: Groq rejected that API key (401) — it looks invalid",
                "ERROR: 403 permission denied for this key"):
            self.assertEqual(classify_cloud_failure(status), "auth",
                             msg=status)

    def test_quota_checked_before_auth(self):
        # A quota body can contain the word "invalid" — it must
        # read as quota, never as a dead key (Phase 18 rule).
        self.assertEqual(
            classify_cloud_failure(
                "ERROR: 429 RESOURCE_EXHAUSTED: invalid request"),
            "quota")

    def test_offline_needs_probe_confirmation(self):
        status = "ERROR: Timed out reaching Google"
        # No probe at all: a network-looking failure is NOT
        # named offline on a guess.
        self.assertIsNone(classify_cloud_failure(status))
        self.assertIsNone(
            classify_cloud_failure(status, offline_probe=lambda: False))
        # Probe confirms the PC cannot reach Google: offline.
        self.assertEqual(
            classify_cloud_failure(status, offline_probe=lambda: True),
            "offline")
        # A probe that raises is unconfirmable: not offline,
        # never a crash.
        def _raising():
            raise RuntimeError("probe broken")
        self.assertIsNone(
            classify_cloud_failure(status, offline_probe=_raising))

    def test_unknown_statuses_classify_none(self):
        for status in (
                "MISSING_API_KEY",
                "ERROR: MODEL_REJECTED: model not supported",
                "LISTENING",
                "DISCONNECTED",
                ""):
            self.assertIsNone(classify_cloud_failure(status), msg=status)

    def test_kind_to_sentence_map(self):
        self.assertEqual(
            fallback_message_for_kind("quota"), QUOTA_FALLBACK_MESSAGE)
        self.assertEqual(
            fallback_message_for_kind("quota", "gemini"),
            QUOTA_FALLBACK_MESSAGE)
        # A BYOK provider names its own transient limit, never
        # the free-allowance day boundary.
        byok = fallback_message_for_kind("quota", "openai")
        self.assertNotEqual(byok, QUOTA_FALLBACK_MESSAGE)
        self.assertIn("rate limit", byok)
        self.assertEqual(
            fallback_message_for_kind("sign_in_expired"),
            SIGN_IN_EXPIRED_MESSAGE)
        self.assertEqual(
            fallback_message_for_kind("auth"), AUTH_FALLBACK_MESSAGE)
        self.assertEqual(
            fallback_message_for_kind("offline"), OFFLINE_FALLBACK_MESSAGE)
        self.assertIsNone(fallback_message_for_kind("nope"))
        self.assertIsNone(fallback_message_for_kind(None))


# ------------------------------------------------------------------ slice 3a: backoff

class TestCloudBackoff(_Phase3ProxyMixin):
    def test_bounds_are_sane(self):
        self.assertEqual(CLOUD_BACKOFF_MIN_SECONDS, 60.0)
        self.assertEqual(CLOUD_BACKOFF_MAX_SECONDS, 300.0)
        self.assertLess(CLOUD_BACKOFF_MIN_SECONDS,
                        CLOUD_BACKOFF_MAX_SECONDS)

    def test_record_returns_bounded_delay(self):
        proxy = self._proxy()
        delay = proxy.record_cloud_backoff(provider="gemini")
        self.assertEqual(delay, self.fixed_delay)
        self.assertGreaterEqual(delay, CLOUD_BACKOFF_MIN_SECONDS)
        self.assertLessEqual(delay, CLOUD_BACKOFF_MAX_SECONDS)
        self.assertEqual(
            proxy.cloud_backoff_remaining(provider="gemini"),
            self.fixed_delay)

    def test_remaining_counts_down_and_expires(self):
        proxy = self._proxy()
        proxy.record_cloud_backoff(provider="gemini")
        self.clock.advance(60.0)
        self.assertEqual(
            proxy.cloud_backoff_remaining(provider="gemini"), 60.0)
        self.assertTrue(proxy._cloud_backoff_active(provider="gemini"))
        self.clock.advance(60.0)
        self.assertEqual(
            proxy.cloud_backoff_remaining(provider="gemini"), 0.0)
        self.assertFalse(proxy._cloud_backoff_active(provider="gemini"))

    def test_delays_are_jittered_not_fixed(self):
        # Real randomness, sampled: every delay inside the
        # stated bounds, and not all the same (jitter).
        proxy = self._proxy()
        proxy._backoff_random = random.uniform
        delays = [proxy.record_cloud_backoff(provider="gemini")
                  for _ in range(50)]
        for delay in delays:
            self.assertGreaterEqual(delay, CLOUD_BACKOFF_MIN_SECONDS)
            self.assertLessEqual(delay, CLOUD_BACKOFF_MAX_SECONDS)
        self.assertGreater(len(set(delays)), 1,
                           msg="delays must differ — jitter, not fixed")

    def test_backoff_is_per_provider(self):
        proxy = self._proxy()
        proxy.record_cloud_backoff(provider="gemini")
        self.assertGreater(
            proxy.cloud_backoff_remaining(provider="gemini"), 0.0)
        self.assertEqual(
            proxy.cloud_backoff_remaining(provider="groq"), 0.0)

    def test_quota_status_records_backoff(self):
        proxy = self._proxy()
        proxy._inner = _FakeCloudInner()
        proxy.on_status_change = lambda s: None
        proxy._forward_status("ERROR: LIVE_QUOTA: 429")
        self.assertTrue(proxy._quota_exhausted)
        self.assertEqual(
            proxy.cloud_backoff_remaining(provider="gemini"),
            self.fixed_delay)
        # A second quota status in the same start does not
        # re-record (the _quota_exhausted guard): one 429, one
        # backoff window.
        self.clock.advance(30.0)
        proxy._forward_status("ERROR: 429 RESOURCE_EXHAUSTED")
        self.assertEqual(
            proxy.cloud_backoff_remaining(provider="gemini"), 90.0)

    def test_byok_429_backs_off_but_never_day_blocks(self):
        # Phase 11 carve-out: a BYOK 429 is transient (minutes),
        # never a free-tier day boundary — the backoff is its
        # only throttle, and no block file is ever written.
        proxy = self._proxy(engine=Engine.OPENAI)
        proxy._inner = _FakeCloudInner()
        proxy._inner.engine = Engine.OPENAI
        proxy.on_status_change = lambda s: None
        proxy._forward_status("ERROR: 429 RESOURCE_EXHAUSTED")
        self.assertTrue(proxy._quota_exhausted)
        self.assertEqual(
            proxy.cloud_backoff_remaining(provider="openai"),
            self.fixed_delay)
        self.assertFalse(self.state_path.exists())
        self.assertFalse(proxy._cloud_quota_blocked_today(provider="openai"))

    def test_gemini_429_backs_off_and_day_blocks(self):
        proxy = self._proxy()
        proxy._inner = _FakeCloudInner()
        proxy.on_status_change = lambda s: None
        proxy._forward_status("ERROR: 429 RESOURCE_EXHAUSTED")
        self.assertTrue(proxy._quota_exhausted)
        self.assertEqual(
            proxy.cloud_backoff_remaining(provider="gemini"),
            self.fixed_delay)
        self.assertTrue(self.state_path.exists())
        self.assertTrue(proxy._cloud_quota_blocked_today(provider="gemini"))


# ------------------------------------------------------------------ slice 3a+3b: forced 429

class TestForced429(_Phase3ProxyMixin):
    def test_forced_429_is_local_reply_plus_backoff_plus_pool_message(self):
        proxy, _cloud, emitted = self._cloud_proxy_with_drop(
            "ERROR: 429 RESOURCE_EXHAUSTED: quota exceeded")
        self.assertTrue(proxy._quota_exhausted)
        self.assertGreater(
            proxy.cloud_backoff_remaining(provider="gemini"), 0.0)
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        self.assertEqual(proxy._engine, Engine.LOCAL)
        status = proxy.provider_status()
        self.assertTrue(status["fallback_active"])
        self.assertEqual(status["fallback_reason"], QUOTA_FALLBACK_MESSAGE)
        # The pool-empty message — not the sign-in sentence,
        # not the offline line.
        self.assertNotIn("sign-in has expired",
                         status["fallback_reason"])
        self.assertNotEqual(status["fallback_reason"],
                            OFFLINE_FALLBACK_MESSAGE)
        fallbacks = [s for s in emitted if s.startswith("FALLBACK:")]
        self.assertEqual(len(fallbacks), 1)
        self.assertIn(QUOTA_FALLBACK_MESSAGE, fallbacks[0])

    def test_backoff_gate_skips_cloud_while_running(self):
        # The start() gate's predicate, proven without driving
        # a whole start(): while the backoff runs the cloud is
        # not re-attempted; once it expires it is.
        proxy = self._proxy()
        proxy.record_cloud_backoff(provider="gemini")
        self.assertTrue(proxy._cloud_backoff_active(provider="gemini"))
        self.clock.advance(120.0)
        self.assertFalse(proxy._cloud_backoff_active(provider="gemini"))


# ------------------------------------------------------------------ slice 3b: forced expired sign-in

class TestForcedSignInExpired(_Phase3ProxyMixin):
    def test_forced_expired_sign_in_is_sign_in_message_verbatim(self):
        proxy, emitted = self._start_failed_proxy(
            "SIGN_IN_EXPIRED: Your Google sign-in has expired or "
            "was revoked — sign in again in Settings.")
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        self.assertEqual(proxy._engine, Engine.LOCAL)
        reason = proxy.provider_status()["fallback_reason"]
        self.assertEqual(reason, SIGN_IN_EXPIRED_MESSAGE)
        self.assertEqual(
            reason,
            "Your Google sign-in has expired or was revoked — sign in "
            "again in Settings.")
        # Never the allowance sentence.
        self.assertNotIn("allowance is used up", reason)
        self.assertNotEqual(reason, OFFLINE_FALLBACK_MESSAGE)
        fallbacks = [s for s in emitted if s.startswith("FALLBACK:")]
        self.assertEqual(len(fallbacks), 1)
        self.assertIn(SIGN_IN_EXPIRED_MESSAGE, fallbacks[0])

    def test_live_client_emits_the_shared_sentence(self):
        # The live client must emit the shared constant, not
        # its own inline copy — the two can never drift apart.
        src = (ROOT / "core" / "voice" / "live_client_lifecycle.py"
               ).read_text(encoding="utf-8")
        self.assertIn("SIGN_IN_EXPIRED_MESSAGE", src)
        self.assertIn(
            "from ..brain.cloud_failure import", src)
        self.assertNotIn(
            '"SIGN_IN_EXPIRED: Your Google sign-in has expired or "',
            src)


# ------------------------------------------------------------------ slice 3b: forced offline

class TestForcedOffline(_Phase3ProxyMixin):
    def test_forced_offline_is_offline_line(self):
        proxy, emitted = self._start_failed_proxy(
            "ERROR: Timed out reaching Google")
        proxy._offline_probe = lambda: True
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        self.assertEqual(proxy._engine, Engine.LOCAL)
        reason = proxy.provider_status()["fallback_reason"]
        self.assertEqual(reason, OFFLINE_FALLBACK_MESSAGE)
        self.assertEqual(reason, "No network — local only")
        # Not the pool-empty or sign-in sentence.
        self.assertNotEqual(reason, QUOTA_FALLBACK_MESSAGE)
        self.assertNotEqual(reason, SIGN_IN_EXPIRED_MESSAGE)
        fallbacks = [s for s in emitted if s.startswith("FALLBACK:")]
        self.assertEqual(len(fallbacks), 1)
        self.assertIn(OFFLINE_FALLBACK_MESSAGE, fallbacks[0])

    def test_reachable_network_failure_is_not_named_offline(self):
        # The probe says the PC CAN reach Google: a
        # network-looking failure stays generic, never the
        # offline line.
        proxy, _emitted = self._start_failed_proxy(
            "ERROR: Timed out reaching Google")
        proxy._offline_probe = lambda: False
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        reason = proxy.provider_status()["fallback_reason"]
        self.assertNotEqual(reason, OFFLINE_FALLBACK_MESSAGE)
        self.assertEqual(reason, "Timed out reaching Google")

    def test_offline_probe_never_touches_network_in_tests(self):
        # The concrete prober takes an injectable connect: a
        # failing fake reads offline, a succeeding fake reads
        # online — no socket is ever opened by this suite.
        self.assertEqual(
            tcp_prober(connect=lambda *a, **k: (_ for _ in ()).throw(
                OSError("no route")))(),
            "offline")

        class _Sock:
            def close(self):
                return None

        self.assertEqual(
            tcp_prober(connect=lambda *a, **k: _Sock())(), "ok")
        self.assertTrue(check_offline(probers=[
            tcp_prober(connect=lambda *a, **k: (_ for _ in ()).throw(
                OSError("no route")))]))
        self.assertFalse(check_offline(probers=[
            tcp_prober(connect=lambda *a, **k: _Sock())]))


# ------------------------------------------------------------------ slice 3c: beta notice

class TestBetaNotice(unittest.TestCase):
    def test_notice_constant_exists(self):
        self.assertEqual(
            pc.FREE_TIER_PROMPT_USE_NOTICE,
            "On the free tier, Google may use your prompts to improve "
            "its products.")

    def test_notice_in_free_cloud_disclosure(self):
        self.assertIn(pc.FREE_TIER_PROMPT_USE_NOTICE,
                      pc.FREE_CLOUD_NOT_GUARANTEED)

    def test_notice_in_gemini_privacy_row(self):
        rows = {row["provider"]: row
                for row in pc.provider_privacy_rows()}
        gemini = rows["gemini"]
        self.assertIn(pc.FREE_CLOUD_NOT_GUARANTEED, gemini["cost"])
        self.assertIn(pc.FREE_TIER_PROMPT_USE_NOTICE, gemini["cost"])

    def test_notice_reaches_the_voice_readable_rows(self):
        # The compare_providers voice tool reads these rows, so
        # the notice is voice-reachable, not GUI-only.
        from core.phase18_voice_tools import compare_providers  # noqa: F401
        rows = pc.provider_privacy_rows()
        gemini = [r for r in rows if r["provider"] == "gemini"]
        self.assertEqual(len(gemini), 1)
        self.assertIn(pc.FREE_TIER_PROMPT_USE_NOTICE,
                      gemini[0]["cost"])


# ------------------------------------------------------------------ GUI fallback lines

class TestGuiFallbackLines(unittest.TestCase):
    def _friendly_fallback(self):
        src = _gui_source("window_widgets_helpers.py")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) \
                    and node.name == "_friendly_fallback":
                body = ast.get_source_segment(src, node)
                break
        else:
            self.fail("_friendly_fallback not found")
        namespace: dict = {}
        exec(body, namespace)  # noqa: S102 — test-only, own tree
        return namespace["_friendly_fallback"]

    def test_quota_line_unchanged(self):
        friendly = self._friendly_fallback()
        out = friendly(QUOTA_FALLBACK_MESSAGE)
        self.assertIn("The free cloud allowance is used up", out)
        self.assertIn("midnight Pacific", out)
        self.assertIn("on-device brain", out)

    def test_sign_in_line_is_the_shared_sentence(self):
        friendly = self._friendly_fallback()
        out = friendly(SIGN_IN_EXPIRED_MESSAGE)
        self.assertTrue(out.startswith(SIGN_IN_EXPIRED_MESSAGE),
                        msg=out)
        self.assertNotIn("allowance is used up", out)

    def test_offline_line_is_the_shared_sentence(self):
        friendly = self._friendly_fallback()
        out = friendly(OFFLINE_FALLBACK_MESSAGE)
        self.assertTrue(out.startswith(OFFLINE_FALLBACK_MESSAGE),
                        msg=out)
        self.assertNotIn("allowance is used up", out)

    def test_generic_network_failure_keeps_old_shape(self):
        friendly = self._friendly_fallback()
        out = friendly("ERROR: connection reset by peer")
        self.assertIn("couldn't be reached", out)
        self.assertNotIn("No network", out)


if __name__ == "__main__":
    unittest.main()
