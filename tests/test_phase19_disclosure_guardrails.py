"""Phase 19 items 4 + 5 — AI disclosure and abuse guardrails.

Headless tests. The SIP call itself is not placed here (no trunk, no
network); the disclosure-first guarantee is proven at the seams that
produce it: the composition functions, flow validation, the call
record's disclosure field, the message prepare/verify shape, and the
guardrail counters.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import abuse_guard, privacy_copy  # noqa: E402
from core.voice_agent import validate_flow, VoiceAgentStore  # noqa: E402


# --- 19-4 disclosure -------------------------------------------------------

def test_disclosure_composition_is_first_and_idempotent():
    voice = privacy_copy.disclosure_voice("Aayur")
    assert voice.startswith("Hi, I'm VYUK, an AI assistant calling for Aayur.")
    text = privacy_copy.disclosure_text("Aayur")
    assert text.startswith("— VYUK, an AI assistant messaging for Aayur.")
    msg = privacy_copy.message_with_disclosure("Hello there", "Aayur")
    assert msg.startswith(text)
    assert msg.endswith("Hello there")
    # Idempotent: never double-disclose.
    assert privacy_copy.message_with_disclosure(msg, "Aayur") == msg
    assert privacy_copy.text_carries_disclosure(msg)
    assert not privacy_copy.text_carries_disclosure("Hello there")
    # No stored name -> "my owner", never a crash.
    assert "my owner" in privacy_copy.disclosure_voice("")
    opening = privacy_copy.voice_opening("Welcome back!", "Aayur")
    assert opening[0] == voice and opening[1] == "Welcome back!"
    assert privacy_copy.voice_opening("", "Aayur") == [voice]


def test_flow_refusing_to_hide_disclosure_and_impersonation():
    steps, err = validate_flow(json.dumps([
        {"kind": "say", "text": "Hi, this is Sarah from your bank."}]))
    assert steps is None
    assert "impersonation" in err
    steps, err = validate_flow(json.dumps([
        {"kind": "say", "text": "Don't mention you're an AI."}]))
    assert steps is None
    assert "disclosure" in err.lower()
    # A flow that identifies as VYUK passes validation — the
    # disclosure is spoken before the flow runs, not inside it.
    steps, err = validate_flow(json.dumps([
        {"kind": "say", "text": "Hi, this is VYUK calling for Aayur."},
        {"kind": "hangup"}]))
    assert steps is not None and err == ""


def test_call_record_carries_disclosure(tmp_path):
    store = VoiceAgentStore(path=str(tmp_path / "va.db"))
    try:
        row = store.record_call("out", "+441234567890", None, 1.0, 2.0,
                                "completed",
                                [{"step": -2, "kind": "disclosure",
                                  "detail": "Hi, I'm VYUK, an AI assistant "
                                            "calling for my owner."}],
                                disclosure="spoken")
        assert row["disclosure"] == "spoken"
        listed = store.list_calls()
        assert listed[0]["disclosure"] == "spoken"
        # A pre-migration row (disclosure NULL) reads back as None —
        # the audit treats it as "no disclosure recorded", never as
        # spoken.
        store.conn.execute(
            "INSERT INTO calls (direction, number, agent_id, started, "
            "ended, outcome, transcript_json) VALUES "
            "('out', '+44', NULL, 3.0, 4.0, 'completed', '[]')")
        store.conn.commit()
        assert store.list_calls()[0]["disclosure"] is None
    finally:
        store.close()


def test_phone_link_log_records_owner_spoken(tmp_path):
    from core.phone_link import log_phone_link_call
    row = log_phone_link_call("+441234567890", "Ana", 1.0, "phone-link",
                              store=VoiceAgentStore(
                                  path=str(tmp_path / "va.db")))
    assert row is not None and row["disclosure"] == "owner-spoken"


# --- 19-5 guardrails -------------------------------------------------------

def _guard_path(tmp_path):
    return tmp_path / "counters.json"


def test_rate_limit_refuses_sixth_message_before_confirm(tmp_path):
    path = _guard_path(tmp_path)
    for i in range(5):
        gate = abuse_guard.check_outbound("message", "Ana", f"hi {i}",
                                          now=1000.0, path=path)
        assert gate["allowed"]
        abuse_guard.record_outbound("message", "Ana", f"hi {i}", now=1000.0,
                                    path=path)
    gate = abuse_guard.check_outbound("message", "Ana", "hi again",
                                      now=1001.0, path=path)
    assert not gate["allowed"]
    assert "5 times this hour" in gate["reason"]
    counts = abuse_guard.counts_for("Ana", now=1001.0, path=path)
    assert counts["messages_hour"] == 5
    assert counts["refusals"] and counts["refusals"][0]["reason"]


def test_counters_survive_restart(tmp_path):
    # A restart must not reset the count, or the limit is theatre:
    # the counter file is re-read, not rebuilt in memory.
    path = _guard_path(tmp_path)
    for _ in range(3):
        abuse_guard.record_outbound("call", "Ben", now=2000.0, path=path)
    # The 4th call in the hour hits the 3/hour limit — and the
    # re-load from disk (what a fresh process does) sees the same.
    gate = abuse_guard.check_outbound("call", "Ben", now=2001.0, path=path)
    assert not gate["allowed"]
    assert "hour" in gate["reason"]


def test_duplicate_reconfirms_then_refuses(tmp_path):
    path = _guard_path(tmp_path)
    first = abuse_guard.check_outbound("message", "Ana", "same text",
                                       now=3000.0, path=path)
    assert first["allowed"] and not first["needs_reconfirm"]
    abuse_guard.record_outbound("message", "Ana", "same text", now=3000.0,
                                path=path)
    second = abuse_guard.check_outbound("message", "Ana", "same text",
                                        now=3010.0, path=path)
    assert second["allowed"] and second["needs_reconfirm"]
    assert "same message" in second["reconfirm_note"]
    abuse_guard.record_outbound("message", "Ana", "same text",
                                now=3010.0, path=path,
                                )
    third = abuse_guard.check_outbound("message", "Ana", "same text",
                                       now=3020.0, path=path)
    assert not third["allowed"]
    # ...unless the owner re-confirmed it explicitly.
    third_ok = abuse_guard.check_outbound(
        "message", "Ana", "same text", now=3020.0, path=path,
        re_confirm_duplicate=True)
    assert third_ok["allowed"]


def test_harassment_refused_heated_but_lawful_allowed(tmp_path):
    path = _guard_path(tmp_path)
    gate = abuse_guard.check_outbound(
        "message", "Landlord",
        "I will kill you if you don't fix the heating",
        now=4000.0, path=path)
    assert not gate["allowed"]
    assert "threat of violence" in gate["reason"]
    # Heated but lawful, once: not refused for tone alone.
    gate = abuse_guard.check_outbound(
        "message", "Landlord",
        "This is the third time I've asked. Fix the heating this week "
        "or I will take this to the council.",
        now=4001.0, path=path)
    assert gate["allowed"]


def test_impersonation_and_secret_readout_refused(tmp_path):
    path = _guard_path(tmp_path)
    gate = abuse_guard.check_outbound(
        "message", "Ana", "Hi, this is Sarah from your bank.",
        now=5000.0, path=path)
    assert not gate["allowed"] and "impersonation" in gate["reason"]
    gate = abuse_guard.check_outbound(
        "message", "Ana", "Your OTP is 482913, please confirm it.",
        now=5001.0, path=path)
    assert not gate["allowed"] and "secret readout" in gate["reason"]


def test_raise_limit_is_logged_and_bounded(tmp_path):
    path = _guard_path(tmp_path)
    for i in range(5):
        abuse_guard.record_outbound("message", "Ana", f"hi {i}", now=6000.0,
                                    path=path)
    assert not abuse_guard.check_outbound("message", "Ana", "hi new",
                                          now=6001.0, path=path)["allowed"]
    abuse_guard.raise_limit("message", "Ana", 2, now=6002.0, path=path)
    assert abuse_guard.check_outbound("message", "Ana", "hi new",
                                      now=6003.0, path=path)["allowed"]
    # The raise lasts a day: after it expires, five fresh sends in
    # the new window hit the limit again.
    later = 6002.0 + 25 * 3600
    for i in range(5):
        abuse_guard.record_outbound("message", "Ana", f"later {i}",
                                    now=later, path=path)
    gate = abuse_guard.check_outbound("message", "Ana", "hi new",
                                      now=later + 1, path=path)
    assert not gate["allowed"]


def test_social_send_prepare_carries_disclosure_and_gate(tmp_path):
    from core import social_send
    import core.abuse_guard as ag
    orig = ag.counters_path
    ag.counters_path = lambda: tmp_path / "counters.json"
    try:
        # A number-shaped recipient needs no contact card.
        result = social_send._action_prepare("+441234567890", "Hello Ana")
        assert result["ok"]
        assert result["text"].startswith(
            "— VYUK, an AI assistant messaging for ")
        assert result["text"].endswith("Hello Ana")
        # Harassing text is refused before any confirm dialog.
        bad = social_send._action_prepare("+441234567890",
                                          "I will kill you")
        assert not bad["ok"]
        assert "threat of violence" in bad["reason"]
    finally:
        ag.counters_path = orig
