import datetime
import errno
import json
import os
from unittest import mock

import pytest


def test_classifier_distinguishes_quota_expired_offline_provider_down():
    from core.brain.cloud_failure import classify_cloud_failure
    from core.brain.brain_session_core import fallback_message_for_kind

    cases = [
        ("ERROR: 429 RESOURCE_EXHAUSTED quota", "quota"),
        ("SIGN_IN_EXPIRED: expired", "sign_in_expired"),
        ("ERROR: invalid_grant unauthorized", "auth"),
        ("ERROR: Groq is having trouble right now (HTTP 503)",
         "provider_down"),
        ("ERROR: connection timed out", "offline"),
    ]
    messages = {}
    for status, kind in cases:
        assert classify_cloud_failure(
            status, offline_probe=lambda: True) == kind
        messages[kind] = fallback_message_for_kind(kind)
    assert "allowance is used up" in messages["quota"]
    assert "sign-in has expired" in messages["sign_in_expired"]
    assert "allowance" not in messages["sign_in_expired"]
    assert "No network" in messages["offline"]
    assert "expired" not in messages["offline"]
    assert "having trouble" in messages["provider_down"]
    assert "connection" not in messages["provider_down"]
    assert len(set(messages.values())) == len(messages)


def test_network_looking_status_not_named_offline_when_probe_reaches():
    from core.brain.cloud_failure import classify_cloud_failure

    assert classify_cloud_failure(
        "ERROR: connection timed out",
        offline_probe=lambda: False) is None
    assert classify_cloud_failure(
        "ERROR: connection timed out",
        offline_probe=lambda: (_ for _ in ()).throw(OSError())) is None


def test_gui_friendly_error_distinguishes_causes():
    from gui.window_widgets_helpers import _friendly_error, _is_fatal_error

    expired = _friendly_error(
        "SIGN_IN_EXPIRED: Your Google sign-in has expired or was revoked")
    assert "sign-in has expired" in expired
    assert "key was rejected" not in expired
    assert _is_fatal_error("SIGN_IN_EXPIRED: expired") is True
    assert "allowance is used up" in _friendly_error("ERROR: 429 quota")
    assert "internet connection" in _friendly_error(
        "ERROR: getaddrinfo failed")
    down = _friendly_error("ERROR: HTTP 503 service unavailable")
    assert "having trouble" in down
    assert "not your connection" in down
    cert = _friendly_error(
        "ERROR: SSL certificate verify failed: certificate expired")
    assert "date and time" in cert


def test_provider_5xx_not_blamed_on_connection_or_key():
    from core.voice.cloud_text_helpers import (
        _classify_http_error, translate_provider_error)

    kind, sentence, fix = translate_provider_error("groq", 503)
    assert kind == "network"
    assert "having trouble" in sentence
    assert "check your connection" not in sentence.lower()
    assert "check your connection" not in fix.lower()
    line = _classify_http_error(502, None, provider="groq")
    assert "having trouble" in line
    assert "not your connection" in line
    kind, sentence, _fix = translate_provider_error(
        "groq", ConnectionError("dns failed"))
    assert "check your connection" in sentence.lower()


def test_refresh_unreachable_is_not_auth_expired():
    from core import google_services_token as token
    from core.google_services_services import _failure_message

    assert token._is_unreachable_refresh_error(
        ConnectionError("getaddrinfo failed")) is True
    assert token._is_unreachable_refresh_error(
        Exception("503 service unavailable")) is True
    assert token._is_unreachable_refresh_error(
        Exception("invalid_grant")) is False
    message = _failure_message("unreachable", "dns failed", "your mail")
    assert "could not reach Google" in message
    assert "dns" not in message.lower()
    assert "has not been removed" in message
    assert "expired" not in message
    assert "expired" in _failure_message("auth", "x", "your mail")


def test_load_credentials_offline_refresh_keeps_token_and_state(tmp_path):
    from core import google_services_token as token

    creds = mock.Mock()
    creds.expired = True
    creds.refresh_token = "refresh"
    creds.refresh.side_effect = ConnectionError("dns getaddrinfo failed")
    with mock.patch.object(token, "_token_path",
                           return_value=tmp_path / "google_token.json"), \
            mock.patch.object(token, "_keyring_token_read",
                              return_value="{}"), \
            mock.patch.object(token, "_read_token_text",
                              return_value="{}"), \
            mock.patch.object(token, "_credentials_from_token_text",
                              return_value=creds), \
            mock.patch.object(token, "_delete_token_file") as delete, \
            mock.patch.dict("sys.modules", {
                "google.oauth2.credentials": mock.Mock(),
                "google.auth.transport.requests": mock.Mock(),
            }):
        result, state, detail = token._load_credentials_detailed()
    assert result is None
    assert state == "unreachable"
    assert "could not reach Google" in detail
    delete.assert_not_called()


def test_resolve_auth_unreachable_distinct_from_expired():
    from core import gemini_oauth

    with mock.patch.object(gemini_oauth, "is_signed_in",
                           return_value=True), \
            mock.patch.object(
                gemini_oauth._token, "_load_credentials_detailed",
                return_value=(None, "unreachable", "dns")):
        assert gemini_oauth.resolve_auth() == ("oauth_unreachable", None)
    with mock.patch.object(gemini_oauth, "resolve_auth",
                           return_value=("oauth_unreachable", None)):
        client, refusal = gemini_oauth.build_oauth_client()
    assert client is None
    assert "could not reach Google" in refusal
    assert "expired" not in refusal
    assert "Nothing was sent" in refusal


def test_google_api_failure_distinguishes_causes():
    from core.google_services_helpers import _google_api_failure

    class HttpErr(Exception):
        def __init__(self, code, text):
            super().__init__(text)
            self.code = code

    assert "allowance" in _google_api_failure(
        HttpErr(429, "rateLimitExceeded"), "your mail")
    assert "sign-in has expired" in _google_api_failure(
        HttpErr(401, "unauthorized"), "your mail")
    down = _google_api_failure(HttpErr(503, "unavailable"), "your mail")
    assert "having trouble" in down
    assert "not your" in down
    off = _google_api_failure(
        ConnectionError("getaddrinfo failed"), "your calendar")
    assert "could not reach Google" in off
    assert "expired" not in off


def test_briefing_calendar_failure_keeps_local_sections():
    from core import morning_briefing as briefing

    with mock.patch.object(
            briefing, "todays_schedule_data",
            return_value={"ok": False,
                          "error": "Couldn't reach Google."}):
        text = briefing.get_morning_briefing(
            triage_fn=lambda: {"ok": False, "error": "mail down."},
            files_fn=lambda: ([{
                "label": "tax form",
                "fire_at": datetime.datetime.now().isoformat()}], None),
            tabs_fn=lambda: "0 tab(s) open")
    assert "Calendar: Couldn't reach Google." in text
    assert "tax form" in text
    assert "No events scheduled" not in text
    assert "schedule is clear" not in text.lower()


def test_updater_clock_skew_never_serves_stale_cache(tmp_path):
    from core.health import updater_quiet_check as quiet

    now = datetime.datetime(2026, 12, 15, 12, 0,
                            tzinfo=datetime.timezone.utc)
    future = now + datetime.timedelta(days=2)
    (tmp_path / "update_last_check.json").write_text(json.dumps({
        "checked_at": future.isoformat(),
        "manual_at": future.isoformat(),
        "state": "up_to_date",
        "result": {"state": "up_to_date", "message": "stale"},
    }), encoding="utf-8")
    due, reason = quiet.quiet_check_due(now, tmp_path)
    assert due is True
    assert "future" in reason
    calls = []
    result = quiet.manual_check(
        now=now, data_dir=tmp_path,
        check_fn=lambda: calls.append(1) or {"state": "error"})
    assert calls == [1]
    assert result["cached"] is False


def test_updater_error_retry_and_manual_debounce_bounded(tmp_path):
    from core.health import updater_quiet_check as quiet

    now = datetime.datetime(2026, 12, 15, 12, 0,
                            tzinfo=datetime.timezone.utc)
    calls = []

    def check():
        calls.append(1)
        return {"state": "error", "message": "offline"}

    quiet.maybe_quiet_check(now=now, data_dir=tmp_path, check_fn=check)
    quiet.maybe_quiet_check(
        now=now + datetime.timedelta(minutes=30),
        data_dir=tmp_path, check_fn=check)
    assert len(calls) == 1
    quiet.maybe_quiet_check(
        now=now + datetime.timedelta(hours=1, minutes=1),
        data_dir=tmp_path, check_fn=check)
    assert len(calls) == 2


def test_disk_full_alarm_write_raises_and_original_intact(tmp_path):
    from core.daily_alarms import AlarmStore

    path = tmp_path / "alarms.json"
    store = AlarmStore(str(path))
    when = datetime.datetime(2026, 12, 16, 9, 0)
    store.add("first", when)
    before = path.read_text(encoding="utf-8")
    full = OSError(errno.ENOSPC, "No space left on device")
    with mock.patch("core.daily_helpers.open",
                    side_effect=full, create=True):
        with pytest.raises(OSError):
            store.add("second", when)
    assert path.read_text(encoding="utf-8") == before
    assert [a.label for a in store.list()] == ["first"]


def test_disk_full_digest_and_quota_block_do_not_claim_success(tmp_path):
    from core import scheduled_agents
    from core.brain.brain_session_core import _write_quota_blocked_day

    with mock.patch.object(scheduled_agents, "digests_path",
                           return_value=str(tmp_path / "d.jsonl")), \
            mock.patch("builtins.open",
                       side_effect=OSError(errno.ENOSPC, "full")):
        ok, reason = scheduled_agents._store_digest({"id": "x"})
    assert ok is False
    assert "unwritable" in reason
    blocker = tmp_path / "blocker"
    blocker.write_text("x", encoding="utf-8")
    assert _write_quota_blocked_day(
        "2026-12-15", blocker / "quota.json") is False


def test_local_alarm_path_works_with_no_network(tmp_path):
    from core.daily_alarms import AlarmStore

    store = AlarmStore(str(tmp_path / "alarms.json"))
    when = datetime.datetime(2026, 12, 15, 9, 0)
    store.add("stand up", when)
    fired = store.tick(when + datetime.timedelta(minutes=1))
    assert [a.label for a in fired] == ["stand up"]
    assert store.tick(when + datetime.timedelta(minutes=2)) == []
    missed = AlarmStore(str(tmp_path / "alarms.json")).check_missed(
        when + datetime.timedelta(hours=1))
    assert missed == []


def test_reconnect_and_backoff_bounds_are_finite():
    from gui.window_widgets_helpers import _RECONNECT_DELAYS
    from core.brain.brain_session_core import (
        CLOUD_BACKOFF_MAX_SECONDS, CLOUD_BACKOFF_MIN_SECONDS)

    assert _RECONNECT_DELAYS == (2, 5, 15, 30)
    assert 0 < CLOUD_BACKOFF_MIN_SECONDS < CLOUD_BACKOFF_MAX_SECONDS <= 300
