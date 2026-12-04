"""Tier 4 Group C fixes — regression tests (receipts / capture / privacy).

Covers the HIGH fix first (accessibility start_capture() checks the
sensitive-window denylist FIRST, via fakes only — no real captures),
plus the Group C MED/LOW fixes that are unit-testable without
Windows, network, or a live capture. Run with the Qt venv,
QT_QPA_PLATFORM=offscreen (most tests here are stdlib-only).
"""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import accessibility_capture_guard as acg  # noqa: E402
from core import capture_guard  # noqa: E402
from core import privacy_copy as pc  # noqa: E402
from core import tool_receipts  # noqa: E402
from core import tool_receipts_normalize as trn  # noqa: E402
from core.tool_receipts_store import ReceiptStore  # noqa: E402
from core import watchers_file_privacy as wfp  # noqa: E402


def _verhoeff_valid_aadhaar():
    """A 12-digit Verhoeff-valid number, built from the module's
    own checker (brute-force the check digit)."""
    base = "12345678901"
    for digit in "0123456789":
        candidate = base + digit
        if capture_guard.verhoeff_valid(candidate):
            return candidate
    raise AssertionError("no Verhoeff-valid check digit found")


def _granted_session():
    """A session opted in + indicator on via the direct-attribute
    test seam (the phaseF pattern), so start_capture tests isolate
    the denylist check from the token flow."""
    grant = acg.grant_session("tier4c-test", "screen")
    grant.opted_in = True
    grant.indicator_on = True
    return grant


class TestAccessibilityDenylistFirst(unittest.TestCase):
    """HIGH: start_capture() checks the sensitive-window denylist
    FIRST — before purpose, opt-in, or indicator."""

    def setUp(self):
        self._prev_probe = capture_guard._probe

    def tearDown(self):
        capture_guard.set_probe(self._prev_probe)

    def test_denylisted_foreground_refuses_even_when_granted(self):
        capture_guard.set_probe(lambda: ("1Password.exe",
                                         "1Password vault"))
        grant = _granted_session()
        with self.assertRaises(acg.CaptureRefusal) as ctx:
            acg.start_capture(grant, "screen")
        self.assertIn("denylist", str(ctx.exception))
        self.assertFalse(grant.capturing)

    def test_denylisted_title_refuses(self):
        capture_guard.set_probe(lambda: ("chrome.exe",
                                         "My Bank - Online Banking"))
        grant = _granted_session()
        with self.assertRaises(acg.CaptureRefusal):
            acg.start_capture(grant, "gaze")

    def test_clean_foreground_proceeds(self):
        capture_guard.set_probe(lambda: ("notepad.exe", "Untitled"))
        grant = _granted_session()
        started = acg.start_capture(grant, "screen")
        self.assertTrue(started["capturing"])

    def test_denylist_check_error_fails_closed(self):
        with mock.patch.object(
                capture_guard, "foreground_capture_block",
                side_effect=RuntimeError("probe exploded")):
            grant = _granted_session()
            with self.assertRaises(acg.CaptureRefusal) as ctx:
                acg.start_capture(grant, "screen")
            self.assertIn("denylist", str(ctx.exception))

    def test_unknown_foreground_is_not_blocked(self):
        # Off-Windows posture: (None, None) never blocks.
        capture_guard.set_probe(lambda: (None, None))
        grant = _granted_session()
        self.assertTrue(acg.start_capture(grant, "screen")["capturing"])


class TestAccessibilityPurpose(unittest.TestCase):
    def test_case_variants_of_denied_refused(self):
        for purpose in ("Surveillance", "SURVEILLANCE",
                        "recording-others", "Recording Others"):
            with self.subTest(purpose=purpose):
                with self.assertRaises(acg.CaptureRefusal):
                    acg.check_purpose(purpose)

    def test_none_empty_and_unknown_refused(self):
        for purpose in (None, "", "   ", "test", "watch-the-user"):
            with self.subTest(purpose=purpose):
                with self.assertRaises(acg.CaptureRefusal):
                    acg.check_purpose(purpose)

    def test_known_purposes_allowed_normalised(self):
        self.assertEqual(
            acg.check_purpose(" GAZE ")["purpose"], "gaze")
        self.assertTrue(acg.check_purpose("head_tracking")["allowed"])


class TestAccessibilityConsentToken(unittest.TestCase):
    def _issue(self, approve=True):
        fake_gate = mock.Mock()
        fake_gate.request_confirmation.return_value = approve
        with mock.patch("core.confirm_gate.request_confirmation",
                        fake_gate.request_confirmation):
            return acg.issue_opt_in_token("sess-1", "gaze")

    def test_opt_in_without_token_refused(self):
        grant = acg.grant_session("sess-1", "gaze")
        with self.assertRaises(acg.CaptureRefusal):
            grant.opt_in()
        self.assertFalse(grant.opted_in)

    def test_opt_in_with_issued_token_works(self):
        grant = acg.grant_session("sess-1", "gaze")
        token = self._issue(approve=True)
        grant.opt_in(token)
        self.assertTrue(grant.opted_in)

    def test_token_for_another_session_refused(self):
        grant = acg.grant_session("sess-2", "gaze")
        token = self._issue(approve=True)  # issued for sess-1
        with self.assertRaises(acg.CaptureRefusal):
            grant.opt_in(token)

    def test_denied_confirm_flow_issues_no_token(self):
        with self.assertRaises(acg.CaptureRefusal):
            self._issue(approve=False)

    def test_indicator_on_needs_token_off_always_allowed(self):
        grant = acg.grant_session("sess-1", "gaze")
        with self.assertRaises(acg.CaptureRefusal):
            grant.set_indicator(True)
        token = self._issue(approve=True)
        grant.opt_in(token)
        # The held token covers set_indicator(True) too.
        grant.set_indicator(True)
        self.assertTrue(grant.indicator_on)
        grant.set_indicator(False)
        self.assertFalse(grant.indicator_on)


class TestAccessibilityRetentionTelemetryDelete(unittest.TestCase):
    def test_add_retention_rejects_past_and_nonnumeric(self):
        grant = acg.grant_session("s", "gaze")
        with self.assertRaises(acg.CaptureRefusal):
            acg.add_retention(grant, "r1", time.time() - 10)
        with self.assertRaises(acg.CaptureRefusal):
            acg.add_retention(grant, "r1", "tomorrow")
        rec = acg.add_retention(grant, "r1", time.time() + 3600)
        self.assertEqual(rec["record_id"], "r1")

    def test_telemetry_walks_nested_and_refuses_nondict(self):
        with self.assertRaises(acg.CaptureRefusal):
            acg.telemetry_submit({"data": {"face_embedding": [1, 2]}})
        with self.assertRaises(acg.CaptureRefusal):
            acg.telemetry_submit({"meta": [{"gaze_trace": "x"}]})
        with self.assertRaises(acg.CaptureRefusal):
            acg.telemetry_submit("face_embedding")
        with self.assertRaises(acg.CaptureRefusal):
            acg.telemetry_submit(None)
        self.assertTrue(
            acg.telemetry_submit({"data": {"brightness": 80}})
            ["submitted"])

    def test_delete_session_retentions_is_scoped_not_frames(self):
        grant = acg.grant_session("s", "gaze")
        acg.add_retention(grant, "r1", time.time() + 3600)
        out = acg.delete_session_retentions(grant)
        self.assertEqual(out["deleted_retentions"], 1)
        self.assertFalse(out["frames_deleted"])
        self.assertEqual(grant.retentions, [])
        # The old name is a deprecated alias with the same scope.
        grant2 = acg.grant_session("s", "gaze")
        out2 = acg.delete_session(grant2)
        self.assertFalse(out2["frames_deleted"])


class TestReceiptHonesty(unittest.TestCase):
    def test_unverified_outcome_is_unknown_not_succeeded(self):
        status, summary = tool_receipts.receipt_outcome_for_result({
            "status": "success",
            "result": "Clicked 'Save' — could not confirm it landed",
            "outcome_verified": False,
            "outcome_evidence": "no re-read available",
            "outcome_kind": "unverified"})
        self.assertEqual(status, "unknown")
        self.assertIn("Clicked 'Save'", summary)

    def test_unverified_failed_stays_failed(self):
        status, _ = tool_receipts.receipt_outcome_for_result({
            "status": "success",
            "result": "Could not write file",
            "outcome_verified": False,
            "outcome_kind": "failed"})
        self.assertEqual(status, "failed")

    def test_verified_success_stays_succeeded(self):
        status, _ = tool_receipts.receipt_outcome_for_result({
            "status": "success",
            "result": "File written",
            "outcome_verified": True,
            "outcome_kind": "succeeded"})
        self.assertEqual(status, "succeeded")

    def test_store_construction_failure_is_noted_not_silent(self):
        tool_receipts.reset_default()
        tool_receipts.reset_receipt_degraded()
        before_guard = tool_receipts.guard_failure_count()
        before_attempt = tool_receipts.attempt_failure_count()
        try:
            with mock.patch.object(
                    tool_receipts, "ReceiptStore",
                    side_effect=RuntimeError("store exploded")):
                self.assertIsNone(tool_receipts.try_find_unknown(
                    tool="send_email", args={}))
                self.assertIsNone(tool_receipts.try_record_attempt(
                    tool="send_email", args={}))
            self.assertGreater(tool_receipts.guard_failure_count(),
                               before_guard)
            self.assertGreater(tool_receipts.attempt_failure_count(),
                               before_attempt)
        finally:
            tool_receipts.reset_default()
            tool_receipts.reset_receipt_degraded()


class TestReceiptNormalize(unittest.TestCase):
    def test_sanitizer_failure_returns_redacted_not_repr(self):
        # A sanitizer that raises must fail closed: "[redacted]",
        # never the raw repr of the value (which could be a secret).
        stub = mock.Mock()
        stub._sanitize_value.side_effect = RuntimeError("boom")
        with mock.patch.dict(
                sys.modules,
                {"core.distribution_hardening": stub}):
            self.assertEqual(trn._sanitize({"password": "hunter2"}),
                             "[redacted]")

    def test_ipv6_brackets_preserved_in_url_normalisation(self):
        self.assertEqual(
            trn.normalize_url_value("HTTP://[::1]:8080/foo/"),
            "http://[::1]:8080/foo")
        self.assertEqual(
            trn.normalize_url_value("http://[::1]/"),
            "http://[::1]")
        # Trailing-slash and case spellings of one IPv6 URL share
        # one guard signature (brackets kept, so no second spelling
        # exists to split it).
        self.assertEqual(
            trn.normalize_url_value("HTTP://[::1]/a/"),
            "http://[::1]/a")
        self.assertEqual(
            set(trn.effect_signatures(
                "open_url", {"url": "http://[::1]/a"}))
            & set(trn.effect_signatures(
                "open_url", {"url": "HTTP://[::1]/a/"})),
            {trn.args_signature(
                "open_url", {"url": "http://[::1]/a"})})


class TestReceiptStore(unittest.TestCase):
    def _store(self, max_lines=5000):
        tmp = tempfile.NamedTemporaryFile(
            suffix=".jsonl", delete=False)
        tmp.close()
        self.addCleanup(lambda: os.path.exists(tmp.name)
                        and os.unlink(tmp.name))
        return ReceiptStore(Path(tmp.name), max_lines=max_lines)

    def test_record_outcome_idempotent_no_double_decrement(self):
        store = self._store()
        args = {"action": "delete", "path": "/tmp/x.txt"}
        a1 = store.record_attempt(tool="file_control", args=args)
        a2 = store.record_attempt(tool="file_control", args=args)
        store.mark_dispatched(a1["receipt_id"])
        store.mark_dispatched(a2["receipt_id"])
        # Two unknowns guard the shared signature.
        self.assertIsNotNone(
            store.find_unknown(tool="file_control", args=args))
        store.record_outcome(a1["receipt_id"], status="succeeded")
        # A duplicate outcome for the SAME receipt must not
        # release the guard for the still-unknown second attempt.
        store.record_outcome(a1["receipt_id"], status="succeeded")
        self.assertIsNotNone(
            store.find_unknown(tool="file_control", args=args))
        store.record_outcome(a2["receipt_id"], status="succeeded")
        self.assertIsNone(
            store.find_unknown(tool="file_control", args=args))

    def test_resolve_unknown_prefers_dispatched_attempt(self):
        store = self._store()
        args = {"action": "delete", "path": "/tmp/y.txt"}
        older = store.record_attempt(tool="file_control", args=args)
        store.mark_dispatched(older["receipt_id"])
        newer = store.record_attempt(tool="file_control", args=args)
        # Newer is undispatched (never ran); the real unknown is
        # the older dispatched one — it must be the one resolved.
        sig = tool_receipts.args_signature("file_control", args)
        self.assertTrue(store.resolve_unknown(
            tool="file_control", args_signature=sig,
            summary="human verified absent"))
        attempts = {a["receipt_id"]: a for a in store.attempts()}
        self.assertEqual(attempts[older["receipt_id"]]["status"],
                         "failed")
        self.assertEqual(attempts[newer["receipt_id"]]["status"],
                         "attempted")

    def test_prune_load_agree_with_blank_lines(self):
        tmp = tempfile.NamedTemporaryFile(
            suffix=".jsonl", delete=False, mode="w",
            encoding="utf-8")
        rows = []
        for i in range(6):
            rows.append(json.dumps({
                "type": "attempt", "receipt_id": f"r{i}",
                "tool": "send_email",
                "args_signature": f"sig{i}",
                "effect_signatures": [f"sig{i}"],
                "status": "attempted", "dispatched": True,
                "created_at": float(i)}))
            rows.append("")  # blank lines interleaved
        tmp.write("\n".join(rows) + "\n")
        tmp.close()
        self.addCleanup(lambda: os.path.exists(tmp.name)
                        and os.unlink(tmp.name))
        store = ReceiptStore(Path(tmp.name), max_lines=3)
        kept = {a["receipt_id"] for a in store.attempts()}
        # The file now holds only the last 3 records; in-memory
        # state must agree, not retain pruned attempts.
        file_rows = [json.loads(line) for line in
                     Path(tmp.name).read_text(
                         encoding="utf-8").splitlines() if line.strip()]
        self.assertEqual(kept,
                         {r["receipt_id"] for r in file_rows})


class TestCaptureGuard(unittest.TestCase):
    def setUp(self):
        self._prev_probe = capture_guard._probe

    def tearDown(self):
        capture_guard.set_probe(self._prev_probe)

    def test_aadhaar_double_space_and_dots_match(self):
        number = _verhoeff_valid_aadhaar()
        grouped = f"{number[0:4]}  {number[4:8]}  {number[8:12]}"
        dotted = f"{number[0:4]}.{number[4:8]}.{number[8:12]}"
        self.assertEqual(
            capture_guard.contains_sensitive_content(
                f"aadhaar {grouped}"),
            "aadhaar-like number")
        self.assertEqual(
            capture_guard.contains_sensitive_content(
                f"aadhaar {dotted}"),
            "aadhaar-like number")
        # Continuous digits still match (the old shape).
        self.assertEqual(
            capture_guard.contains_sensitive_content(
                f"aadhaar {number}"),
            "aadhaar-like number")

    def test_bank_title_keyword_denylisted(self):
        capture_guard.set_probe(
            lambda: ("chrome.exe", "HDFC Bank - Accounts"))
        self.assertIsNotNone(capture_guard.foreground_capture_block())
        capture_guard.set_probe(
            lambda: ("chrome.exe", "Welcome to Riverbank News"))
        # "bank" is a substring keyword: even a lookalike title
        # is refused (fail-closed direction for banking titles).
        self.assertIsNotNone(capture_guard.foreground_capture_block())

    def test_gate_evidence_span_screens_all_string_values(self):
        number = _verhoeff_valid_aadhaar()
        span, reason = capture_guard.gate_evidence_span({
            "source": "screenshot",
            "detail": f"aadhaar {number}",
            "note": "routine"})
        self.assertIsNone(span)
        self.assertIsNotNone(reason)

    def test_ensure_capture_allowed_denylist_first(self):
        # A denylisted foreground must yield the denylist reason,
        # not the durable-grant / never-decided reason.
        capture_guard.set_probe(
            lambda: ("1Password.exe", "1Password"))
        allowed, message = capture_guard.ensure_capture_allowed(
            "camera")
        self.assertFalse(allowed)
        self.assertIn("denylist", message)

    def test_configured_denylist_merges_with_defaults(self):
        real_config_value = capture_guard._config_value

        def _fake(name, default=None):
            if name == "capture_denylist_title_keywords":
                return ["my custom vault"]
            return real_config_value(name, default)

        with mock.patch.object(capture_guard, "_config_value",
                               side_effect=_fake):
            keywords = capture_guard._denylist_title_keywords()
        self.assertIn("my custom vault", keywords)
        # Defaults survive a partial config (no silent wipe).
        self.assertIn("1password", keywords)
        self.assertIn("bank", keywords)


class TestWatchersPrivacy(unittest.TestCase):
    def test_file_sniffer_rejects_escape_names(self):
        for name in ("../secret.txt", "..\\secret.txt",
                     "sub/dir/file.txt", "..", ""):
            with self.subTest(name=name):
                self.assertIsNone(wfp._probe_file_sniffer(name))

    def test_clipboard_probe_emits_no_fingerprint(self):
        # Off Windows the probe is None; on Windows it must be a
        # (category, length) pair — category + length only, no
        # hash of the clipboard text.
        result = wfp._probe_clipboard()
        if result is not None:
            self.assertEqual(len(result), 2)
            self.assertIsInstance(result[0], str)
            self.assertIsInstance(result[1], int)

    def test_mic_camera_users_none_when_never_probed(self):
        prev = wfp._privacy_state_cache
        try:
            wfp._privacy_state_cache = None
            self.assertIsNone(wfp.current_mic_users())
            self.assertIsNone(wfp.current_camera_users())
            self.assertIsNone(
                wfp.current_privacy_state()["active"])
            wfp._set_cached_privacy_state(frozenset())
            self.assertEqual(wfp.current_mic_users(), [])
            self.assertEqual(wfp.current_camera_users(), [])
        finally:
            wfp._privacy_state_cache = prev


class TestPlatformProbeDiagnosis(unittest.TestCase):
    def test_absent_device_beats_unknown_os_state(self):
        from core.platform_permission_probe import (
            UNKNOWN, diagnose_microphone)
        headline, fix = diagnose_microphone(
            "granted", {"state": UNKNOWN, "master": UNKNOWN},
            {"device": "absent",
             "detail": "Default microphone is disabled."})
        self.assertIn("no microphone", headline)
        self.assertIn("no working", fix)


class TestPrivacyCopy(unittest.TestCase):
    def test_world_card_narrows_delete_claim_to_mail(self):
        self.assertIn("She can never delete your mail",
                      pc.WORLD_CARD)
        self.assertNotIn("She can never delete anything",
                         pc.WORLD_CARD)

    def test_privacy_promise_qualifies_wake_word_listening(self):
        self.assertIn("wake-word listening", pc.PRIVACY_PROMISE)
        self.assertNotIn("The mic is off until you talk to VYUK.",
                         pc.PRIVACY_PROMISE)


if __name__ == "__main__":
    unittest.main()
