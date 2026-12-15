"""Brain track Phase 3 — cloud-failure classification + offline probe.

One shared place that maps a cloud failure to the ONE sentence the
user hears — the voice reply, the GUI fallback line, and the
Settings truth line all read the same sentence from here, never
three paraphrases that can drift (the QUOTA_FALLBACK_MESSAGE rule
in core/brain/brain_session_core.py).

The three failure kinds (plan §2 Phase 3, slice 3b):

* ``quota`` — the free cloud allowance is used up. Sentence:
  brain_session_core.QUOTA_FALLBACK_MESSAGE (per-provider variant
  via quota_fallback_message); this module only classifies.
* ``sign_in_expired`` — the Google sign-in expired or was revoked.
  Sentence: SIGN_IN_EXPIRED_MESSAGE, verbatim the sentence the
  live client emits (core/voice/live_client_lifecycle.py) — it
  must never be shown as "allowance used up".
* ``offline`` — the PC cannot reach Google. Sentence:
  OFFLINE_FALLBACK_MESSAGE, one plain line.

A fourth kind, ``auth``, is the mid-session dead sign-in (a grant
revoked mid-session, a 401 with auth wording) — its sentence is
brain_session_core.AUTH_FALLBACK_MESSAGE, kept distinct from the
expired-sign-in sentence because the Phase 18 tests pin it and
because the fix differs (re-sign-in now vs the session already
dropped). The classifier returns the kind; the caller maps the
kind to the sentence with fallback_message_for_kind() in
brain_session_core.py.

Order is load-bearing (mirrors live_client_error_cost and the
proxy trampoline): quota first (a quota body can contain the word
"invalid", which an auth check would misread), then
sign-in-expired, then auth, then offline.

Offline detection (plan §2 Phase 3 grounding gap): the tree had
NO concrete connectivity check — core/resilience/
resilience_connectivity.py has only the pure verdict functions
(probe_truth / multi_probe: probers are injected, none is a real
network probe) and boot_sequence consumes driver-supplied probe
results. So this module adds the one small concrete prober the
brain path needs: a single TCP connect to the Gemini API host
(the host the cloud brain needs anyway), one attempt, no retry,
bounded by a short timeout. ``check_offline`` reuses the
resilience verdict functions; ``default_offline_probe`` is the
zero-arg seam the brain proxy holds (injectable in tests, so no
test ever touches the network).

Qt-free, stdlib only. Nothing here imports the tree.
"""

from __future__ import annotations

import os
import socket

# Brain track Phase 4 (4a-ii): the billing-mode flag — the switch
# that swaps the "free allowance" wording to paid wording once
# billing is on for project vyuk-515320. Billing is a project
# property, not a code property (core/gemini_oauth.build_bearer_client
# builds from the OAuth Bearer token either way); the code's job
# is only to stop naming the free tier once billing starts.
#
# Shape — deliberately NOT a config_spec field: five suites pin
# the spec field count at 137, and this is a launch-time ops
# switch, not a user setting. The precedent is the ledger's
# VYUK_DAILY_CLOUD_REQUEST_BUDGET escape hatch (cost_ledger
# _env_request_budget): read straight from the environment, at
# call time, so flipping it in a test build (or in .env at
# launch) swaps the wording with no code change. One reader,
# here, so the three wording sites (the quota sentence in
# brain_session_core, the ledger warnings in cost_ledger, the
# disclosure copy in privacy_copy) can never disagree about
# which mode is on. Values: "free" (default) / "paid".
# Anything unset, blank, or unrecognised reads as "free" —
# the fail-safe direction is the current wording, never a
# claim of paid billing nobody turned on.
BILLING_MODE_ENV = "VYUK_BILLING_MODE"
BILLING_MODE_FREE = "free"
BILLING_MODE_PAID = "paid"


def billing_mode(explicit=None, environ=None) -> str:
    """The cloud-brain billing mode: "free" or "paid".
    ``explicit`` (a caller-supplied mode) wins; otherwise the
    VYUK_BILLING_MODE env var is read at call time. The value
    is stripped and lower-cased; only "paid" selects paid —
    anything else (unset, blank, a typo) is "free". Never
    raises on an unusable input."""
    try:
        raw = explicit
        if raw is None:
            source = os.environ if environ is None else environ
            raw = source.get(BILLING_MODE_ENV)
        if isinstance(raw, str) and raw.strip().lower() == BILLING_MODE_PAID:
            return BILLING_MODE_PAID
    except Exception:  # noqa: BLE001 — an unreadable flag is free
        pass
    return BILLING_MODE_FREE


def is_paid_billing(explicit=None, environ=None) -> bool:
    """True once billing is on (see billing_mode)."""
    return billing_mode(explicit=explicit, environ=environ) == BILLING_MODE_PAID

# Brain track Phase 3 (3b): the offline sentence — one plain line,
# shared by the voice reply, the GUI line, and the Settings truth
# line. The plan's wording, verbatim.
OFFLINE_FALLBACK_MESSAGE = "No network — local only"

PROVIDER_DOWN_MESSAGE = (
    "the cloud service is having trouble right now; on-device "
    "brain for now - try again shortly")

# Brain track Phase 3 (3b): the expired-sign-in sentence — verbatim
# the sentence the live client emits with the SIGN_IN_EXPIRED
# status (core/voice/live_client_lifecycle.py). The live client
# imports this constant, so the two can never drift apart; a test
# pins the status prefix + this sentence.
SIGN_IN_EXPIRED_MESSAGE = (
    "Your Google sign-in has expired or was revoked — sign in "
    "again in Settings."
)

# Brain track Phase 2 (2c): the cap-hit sentence — one plain
# line, shared by the voice reply, the GUI line, and the
# Settings truth line. The plan's wording, with the numbers
# filled in: it names the cap (``budget``), the turns used
# (``requests``), and the reset (midnight Pacific).
#
# It is DISTINCT from the pool-empty sentence
# (brain_session_core.QUOTA_FALLBACK_MESSAGE — "the free cloud
# allowance is used up"): the pool ran out for everyone
# (Google refused), the cap ran out for this user (VYUK
# stopped sending). It is also NOT a classifier kind: the cap
# is a local enforcement decision (the ledger's count hit the
# cap), not a cloud failure — classify_cloud_failure only maps
# cloud failures, so no "cap_hit" kind is added there. The
# sentence map (brain_session_core.fallback_message_for_kind)
# carries the "cap_hit" kind instead, so any caller that has
# the counts can ask for the sentence by kind.
def cap_hit_message(requests=None, budget=None):
    """The shared cap-hit sentence. With both counts: "You've
    used 50 of your 50 cloud turns for today — local brain
    until midnight Pacific." Without them the sentence names
    no number (the caller that has the count always passes
    it). Never raises on unusable counts — a bad count reads
    as no count."""
    next_step = (" The on-device brain keeps working. Your own "
                 "provider key in Settings > Advanced is not "
                 "counted against this limit, or wait until "
                 "midnight Pacific for the shared limit to reset.")
    try:
        if requests is not None and budget is not None:
            return ("You've used %d of your %d cloud turns "
                    "for today - local brain until midnight "
                    "Pacific.%s"
                    % (int(requests), int(budget), next_step))
    except (TypeError, ValueError):
        pass
    return ("You've used your cloud turns for today - "
            "local brain until midnight Pacific." + next_step)


# Status-text markers for a quota / rate-limit refusal. Moved here
# verbatim from core/brain/brain_session_core.py (which keeps
# _QUOTA_STATUS_MARKERS / _is_quota_status as aliases) so the
# classifier, the proxy, the GUI, and the diagnostic can never
# disagree about what counts as quota. Kept as a string list
# because the proxy only ever sees status STRINGS, never the
# exception _is_quota_error takes.
QUOTA_STATUS_MARKERS = (
    "live_quota", "quota", "429", "resource_exhausted",
    "resource exhausted", "rate limit", "rate_limit",
    "ratelimit", "too many requests",
)

# Status-text markers for an auth refusal (a dead sign-in, not a
# missing one). Moved here verbatim from brain_session_core.py
# (which keeps _AUTH_STATUS_MARKERS / _is_auth_status as aliases).
# Checked AFTER quota: a quota body can contain the word
# "invalid", which an auth check would misread as a key problem.
# Deliberately NOT matched: bare "api key" (MISSING_API_KEY is no
# key configured, not a dead one) and bare "invalid" (quota bodies
# contain it). A bare 401 / 403 with no wording is not matched
# either — the code alone in a status string is too weak.
AUTH_STATUS_MARKERS = (
    "invalid_grant", "unauthenticated", "unauthorized",
)

# Status-text markers for a network / offline-looking failure.
# Mirrors the GUI's network branch (gui/window_widgets_helpers
# _friendly_error / _friendly_fallback: "timed out", "timeout",
# "connection", "network", "unreachable", "name or service",
# "getaddrinfo", "ssl", "dns") so the brain and the GUI name the
# same failures offline. A network-looking status is only NAMED
# offline when the probe confirms it (see classify_cloud_failure)
# — a Google-side outage is not the PC being offline.
OFFLINE_STATUS_MARKERS = (
    "timed out", "timeout", "connection", "network",
    "unreachable", "name or service", "getaddrinfo", "ssl",
    "dns", "websocket",
)

# The host the cloud brain needs. The offline probe connects here
# and nowhere else: reaching Google's API host is the exact
# question, not "the internet" in general.
OFFLINE_PROBE_HOST = "generativelanguage.googleapis.com"
OFFLINE_PROBE_PORT = 443
# One attempt, bounded: a hanging probe used to block the caller
# indefinitely (Tier 4 L3). 3 s is long enough for a slow link,
# short enough for a failure path.
OFFLINE_PROBE_TIMEOUT_S = 3.0


def is_quota_status_text(status: str) -> bool:
    """True when a status string is a quota / rate-limit refusal."""
    low = (status or "").lower()
    return any(marker in low for marker in QUOTA_STATUS_MARKERS)


def is_auth_status_text(status: str) -> bool:
    """True when a status string is an auth refusal — the sign-in
    is dead (see AUTH_STATUS_MARKERS). Pure string match."""
    low = (status or "").lower()
    if any(marker in low for marker in AUTH_STATUS_MARKERS):
        return True
    if ("401" in low or "403" in low) and any(
            marker in low for marker in (
                "api key", "api_key", "invalid", "permission")):
        return True
    return False


def is_sign_in_expired_status(status: str) -> bool:
    """True when a status string is the live client's
    SIGN_IN_EXPIRED report — the stored sign-in expired or was
    revoked before the session could connect. Distinct from a
    mid-session auth drop (is_auth_status_text): the fix is
    "sign in again", and the sentence is SIGN_IN_EXPIRED_MESSAGE,
    never the allowance sentence."""
    return "sign_in_expired" in (status or "").lower()


PROVIDER_DOWN_STATUS_MARKERS = (
    "http 500", "http 502", "http 503", "http 504",
    "500 internal", "502 bad gateway", "503 unavailable",
    "503 service", "504 gateway", "service unavailable",
    "temporarily unavailable", "internal error",
    "internal_error", "server error", "bad gateway",
    "gateway timeout",
)


def is_provider_down_status_text(status: str) -> bool:
    low = (status or "").lower()
    return any(marker in low for marker in PROVIDER_DOWN_STATUS_MARKERS)


def is_offline_status_text(status: str) -> bool:
    """True when a status string LOOKS like a network failure.
    Looking offline is not being offline — the caller must
    confirm with the probe (classify_cloud_failure does)."""
    low = (status or "").lower()
    return any(marker in low for marker in OFFLINE_STATUS_MARKERS)


def classify_cloud_failure(status, offline_probe=None):
    """The one shared classification: a failure status string ->
    a kind, or None when it names no known kind.

    Kinds: "quota", "sign_in_expired", "auth", "offline". Order
    is load-bearing: quota, then sign-in-expired, then auth, then
    offline (see module docstring).

    ``offline_probe`` is a zero-arg callable returning True when
    the PC is offline (default_offline_probe). It is consulted
    ONLY for a network-looking status, and only then is the
    failure named "offline": without a probe, or when the probe
    says the PC can reach Google, a network-looking status
    classifies as None (unknown — the caller uses its generic
    sentence) rather than claiming offline on a guess. A probe
    that raises is unconfirmable evidence: also None, never a
    crash. Pure except for the probe call; never raises.
    """
    try:
        if is_quota_status_text(status):
            return "quota"
        if is_sign_in_expired_status(status):
            return "sign_in_expired"
        if is_auth_status_text(status):
            return "auth"
        if is_provider_down_status_text(status):
            return "provider_down"
        if is_offline_status_text(status) and offline_probe is not None:
            try:
                if bool(offline_probe()):
                    return "offline"
            except Exception:  # noqa: BLE001 — unconfirmable: not offline
                return None
        return None
    except Exception:  # noqa: BLE001 — classification never raises
        return None


def tcp_prober(host: str = OFFLINE_PROBE_HOST,
               port: int = OFFLINE_PROBE_PORT,
               timeout: float = OFFLINE_PROBE_TIMEOUT_S,
               connect=None):
    """A zero-arg prober callable returning "ok" / "offline": one
    TCP connect to (host, port), one attempt, no retry, bounded
    by ``timeout``. ``connect`` is the injectable seam (tests pass
    a fake; production uses socket.create_connection). A connect
    that raises — DNS failure, refused, timeout — is "offline"
    evidence, not an error. Never raises."""
    opener = connect if connect is not None else socket.create_connection

    def _probe() -> str:
        sock = None
        try:
            sock = opener((host, port), timeout)
            return "ok"
        except Exception:  # noqa: BLE001 — a failed probe is evidence
            return "offline"
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:  # noqa: BLE001 — close is best-effort
                    pass

    return _probe


def check_offline(probers=None) -> bool:
    """True when the PC cannot reach Google — the verdict from
    the supplied probers (default: one TCP probe of the Gemini
    API host). Reuses the resilience verdict functions
    (probe_truth / multi_probe): no evidence is not online, and
    only a clean "offline" verdict counts — "weak" (partial
    evidence) is not named offline. Never raises; an unusable
    prober list reads as offline (no evidence is not online).
    """
    if probers is None:
        probers = [tcp_prober()]
    try:
        from ..resilience import resilience_connectivity as _rc

        return _rc.multi_probe(probers)["verdict"] == "offline"
    except Exception:  # noqa: BLE001 — resilience unavailable: direct read
        try:
            results = []
            for prober in probers:
                try:
                    verdict = prober()
                except Exception:  # noqa: BLE001 — a failed probe is evidence
                    verdict = "offline"
                results.append(
                    verdict if verdict in ("ok", "portal", "weak", "offline")
                    else "offline")
            if not results:
                return True
            return all(result == "offline" for result in results)
        except Exception:  # noqa: BLE001 — no evidence is not online
            return True


def default_offline_probe():
    """The zero-arg offline seam the brain proxy holds: True when
    the PC cannot reach Google (default TCP probe). Injectable in
    tests — a test passes its own lambda and no network is ever
    touched."""
    return lambda: check_offline()
