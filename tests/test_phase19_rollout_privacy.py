"""Phase 19 items 9 + 10 — staged rollout and the privacy flip."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import capture_guard  # noqa: E402
from core.health import updater_policy  # noqa: E402


# --- 19-9 staged rollout ----------------------------------------------------

def test_rollout_percentage_is_deterministic_per_install():
    manifest = {"version": "6.4.0", "rollout_pct": 10}
    first = updater_policy.rollout_eligible(manifest, "abc123")
    second = updater_policy.rollout_eligible(manifest, "abc123")
    assert first == second  # same install, same answer, every time
    # At 100% everyone is offered it (the old behaviour).
    assert updater_policy.rollout_eligible(
        {"version": "6.4.0", "rollout_pct": 100}, "abc123")["eligible"]
    # At 0% nobody is.
    assert not updater_policy.rollout_eligible(
        {"version": "6.4.0", "rollout_pct": 0}, "abc123")["eligible"]
    # A malformed rollout_pct is a broken feed, not a guess.
    bad = updater_policy.rollout_eligible(
        {"version": "6.4.0", "rollout_pct": 150}, "abc123")
    assert bad.get("malformed") and not bad["eligible"]


def test_rollout_cohort_opt_in_beats_percentage():
    manifest = {"version": "6.4.0", "rollout_pct": 0,
                "cohorts": ["internal", "early"]}
    # 0% but opted into early -> offered.
    got = updater_policy.rollout_eligible(manifest, "abc123",
                                          opted_in=["early"])
    assert got["eligible"] and got["cohort"] == "early"
    assert "early group" in got["reason"]
    # Not opted in -> not offered.
    assert not updater_policy.rollout_eligible(
        manifest, "abc123", opted_in=[])["eligible"]


def test_rollout_revoked_never_offered():
    manifest = {"version": "6.4.0", "revoked": True}
    got = updater_policy.rollout_eligible(manifest, "abc123",
                                          opted_in=["early"])
    assert not got["eligible"] and got["revoked"]
    assert "pulled back" in got["reason"]
    manifest2 = {"version": "6.4.0",
                 "revoked_versions": ["6.4.0", "6.3.9"]}
    assert updater_policy.rollout_eligible(
        manifest2, "abc123")["revoked"]


def test_install_id_is_stable_and_not_an_identity(tmp_path):
    first = updater_policy.install_id(tmp_path)
    second = updater_policy.install_id(tmp_path)
    assert first == second and len(first) == 32
    assert all(c in "0123456789abcdef" for c in first)
    # Opt-in: early yes, internal no (the owner's cohort only).
    assert updater_policy.set_cohort_opt_in("early", True,
                                            tmp_path)["ok"]
    assert updater_policy.opted_in_cohorts(tmp_path) == ["early"]
    assert not updater_policy.set_cohort_opt_in("internal", True,
                                                tmp_path)["ok"]
    assert updater_policy.set_cohort_opt_in("early", False,
                                            tmp_path)["ok"]
    assert updater_policy.opted_in_cohorts(tmp_path) == []


# --- 19-10 privacy flip -----------------------------------------------------

def test_denylist_config_is_additive_only():
    status = capture_guard.denylist_config_status()
    assert status["additive_only"] and status["defaults_intact"]
    assert "1password" in " ".join(status["effective_processes"]).lower() \
        or any("1password" in p for p in status["effective_processes"])
    # The defaults are present whatever the config says — tested
    # through the effective set, which always includes them.


def test_classify_banking_medical_and_luhn_gate():
    # A real card number (Luhn-valid test number) classifies banking.
    assert capture_guard.classify_sensitive_content(
        "card 4242 4242 4242 4242") == "banking"
    # A bare digit run that FAILS Luhn does not match — innocent
    # long numbers are not banking content.
    assert capture_guard.classify_sensitive_content(
        "order 1234567890123456") is None
    assert capture_guard.classify_sensitive_content(
        "Your bank statement is ready") == "banking"
    assert capture_guard.classify_sensitive_content(
        "The prescription was renewed") == "medical"
    assert capture_guard.classify_sensitive_content(
        "The error dialog says file not found") is None
    assert capture_guard.luhn_valid("4242424242424242")
    assert not capture_guard.luhn_valid("4242424242424241")


def test_purpose_check_names_asks_denies():
    assert capture_guard.purpose_allows("banking", "banking") == "allow"
    assert capture_guard.purpose_allows(None, "banking") == "ask"
    assert capture_guard.purpose_allows("general", "medical") == "ask"
    assert capture_guard.purpose_allows("medical", "banking") == "deny"
    assert capture_guard.purpose_allows(None, None) == "allow"
    assert capture_guard.purpose_allows("banking", None) == "allow"


def test_span_decision_ask_for_unnamed_bank_statement():
    # Unnamed task + bank statement on screen -> ASK, not a read.
    decision, reason = capture_guard.evidence_span_decision(
        "screenshot", "Your bank statement is ready", need=None)
    assert decision == "ask"
    assert "bank statement" in reason or "banking" in reason
    # The same span, with the task naming banking -> allow.
    decision, _ = capture_guard.evidence_span_decision(
        "screenshot", "Your bank statement is ready", need="banking")
    assert decision == "allow"
    # The task asked for something else entirely -> deny.
    decision, _ = capture_guard.evidence_span_decision(
        "screenshot", "Your bank statement is ready",
        need="error dialog")
    assert decision == "deny"
    # The old (bool) contract: an ask is not a silent read.
    allowed, reason = capture_guard.evidence_span_allowed(
        "screenshot", "Your bank statement is ready")
    assert allowed is False and "do you want me to read it" in reason
    # Plain text still passes.
    allowed, _ = capture_guard.evidence_span_allowed(
        "screenshot", "The error dialog says file not found")
    assert allowed is True


def test_denylist_floor_and_one_task_exception():
    capture_guard.set_probe(lambda: ("1Password.exe", "1Password"))
    try:
        decision, _ = capture_guard.evidence_span_decision(
            "screenshot", "some text", need="banking")
        assert decision == "deny"  # denylist floor, even named
        # The owner grants one read; it works exactly once.
        assert capture_guard.grant_one_task_exception("1password")
        decision, _ = capture_guard.evidence_span_decision(
            "screenshot", "some text", need="banking")
        assert decision == "allow"
        decision, _ = capture_guard.evidence_span_decision(
            "screenshot", "some text", need="banking")
        assert decision == "deny"  # never remembered
    finally:
        capture_guard.clear_probe()
        capture_guard._ONE_TASK_EXCEPTIONS.clear()


def test_aadhaar_otp_still_refuse_always():
    # The inner ring is purpose-blind: a named read does not get an
    # Aadhaar number or an OTP through.
    assert capture_guard.contains_sensitive_content(
        "Your OTP is 482913, it expires in 5 minutes") == "otp code"
    decision, _ = capture_guard.evidence_span_decision(
        "screenshot", "Your OTP is 482913, it expires in 5 minutes",
        need="banking")
    assert decision == "deny"
