"""Wave 4a voice-path proofs (wiring-fix plan §3, rows W-06, W-47,
W-50, W-51, W-70; W-49 closed by owner decision D-49, no voice
proof).

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly, no injectable is
passed at the funnel boundary. The only fakes are the seams the
production code already owns (the Phone Link driver/store, the
contact-card store, the social_send screen reader / URL opener /
Enter presser, the Google consent flow) — the voice path itself
is real, including the confirm gate: a gated tool with no approval
runs nothing.

Row map:
  W-06  "Am I on a call?" -> "Yes, with Mum, 12 minutes" /
        "No call in progress." (phone_link_status)
  W-47  "List my contacts" -> the list, spoken, capped at 20
        (list_contacts)
  W-49  CLOSED BY DECISION D-49 (WebRTC hold kept, deferred) — no
        tool, no voice proof; the gate entry records it (see
        tests/test_voice_wiring_gate.py).
  W-50  "What did Mum send me on WhatsApp?" -> the recent
        messages, read aloud (social_send, action read)
  W-51  "Send this to Priya on Telegram" -> sent over t.me
        (social_send, platform telegram)
  W-70  "Connect Google" -> the sign-in flow starts / "already
        connected" (connect_google; disconnect is W-20, reused,
        not duplicated)
"""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import core.confirm_gate as confirm_gate
from core import phone_link
from core import injection
from core import social_send as ss
from core.funnel.tool_classification import tool_tier_static
from core.funnel.tools_gate import _needs_confirmation
from core.funnel.tools_handlers import reset_tool_budget
from core.funnel.tools_registry import tools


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


def _json(payload):
    text = _result(payload)
    if isinstance(text, str):
        start = text.find("{")
        end = text.rfind("}")
        if start > 0 and end > start:
            text = text[start:end + 1]
    return json.loads(text)


# ---------------------------------------------------------------------------
# W-06 — "Am I on a call?" (phone_link_status)
# ---------------------------------------------------------------------------

class _FakeDriver(phone_link.PhoneLinkDriver):
    """Fake Phone Link state: the call state is scripted."""

    def __init__(self, call_state="in_call"):
        self._call_state = call_state

    def app_present(self):
        return True, "fake"

    def phone_paired(self):
        return True, "Fake Phone"

    def bluetooth_on(self):
        return True, "fake"

    def calls_permission_on(self):
        return True, "fake"

    def read_call_state(self):
        return {"state": self._call_state, "detail": "fake"}


class _FakeStore:
    """Stand-in for VoiceAgentStore: one open Phone Link row."""

    def __init__(self, rows=None):
        self.rows = list(rows or [])

    def latest_open_phone_link_call(self):
        for row in reversed(self.rows):
            if (row["direction"] == "out"
                    and row["agent_id"] is None
                    and row["outcome"] == "phone-link"
                    and row["ended"] is None):
                return dict(row)
        return None

    def update_call_end(self, call_id, ended, outcome=None, note=None):
        for row in self.rows:
            if row["id"] == call_id:
                row["ended"] = ended
                return dict(row)
        return None


def _contacts():
    return [
        ("Priya", "phone: +91 98765 43210"),
        ("Mum", "phone: +44 7000 111111"),
        ("Mum", "email: mum@example.com"),
    ]


class PhoneLinkStatusTests(unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        self._orig_inject = dict(phone_link._PHONE_LINK_INJECT)
        # An open call to Mum, started 12 minutes ago.
        row = {"id": 1, "direction": "out", "number": "447000111111",
               "agent_id": None, "started": time.time() - 720,
               "ended": None, "outcome": "phone-link",
               "transcript": [], "disclosure": None}
        phone_link._PHONE_LINK_INJECT = {
            "driver": _FakeDriver(call_state="in_call"),
            "store": _FakeStore([row]),
            "contacts_loader": _contacts,
        }

    def tearDown(self):
        phone_link._PHONE_LINK_INJECT = self._orig_inject

    def test_status_names_caller_and_duration(self):
        """'Am I on a call?' -> 'Yes, with Mum, 12 minutes'."""
        speech = _result(_call("phone_link_status", {}))
        self.assertIn("Yes, with Mum", speech)
        self.assertIn("12 minutes", speech)

    def test_status_idle(self):
        """No call -> 'No call in progress.'"""
        phone_link._PHONE_LINK_INJECT = {
            "driver": _FakeDriver(call_state="idle"),
            "store": _FakeStore([]),
            "contacts_loader": _contacts,
        }
        speech = _result(_call("phone_link_status", {}))
        self.assertIn("No call in progress", speech)

    def test_status_is_a_free_read(self):
        self.assertFalse(_needs_confirmation("phone_link_status", {}))
        self.assertEqual(tool_tier_static("phone_link_status")[0], "T0")

    def test_status_matcher(self):
        self.assertTrue(
            phone_link.matches_phone_link_status("Am I on a call?"))
        self.assertTrue(phone_link.matches_phone_link_status(
            "Is there a call in progress?"))
        self.assertTrue(phone_link.matches_phone_link_status(
            "who am I talking to?"))
        self.assertFalse(phone_link.matches_phone_link_status("call mum"))
        self.assertFalse(phone_link.matches_phone_link_status(
            "am I on a call with mum tomorrow?"))

    def test_status_turn_inside_a_voice_turn(self):
        """The deterministic matcher routes the question to the
        tool — the status answer literally reaches the tool."""
        from core.voice_origin import voice_turn

        with voice_turn():
            consumed, message = phone_link.try_live_phone_link_turn(
                "Am I on a call?")
        self.assertTrue(consumed)
        self.assertIn("Yes, with Mum", message)
        self.assertIn("12 minutes", message)

    def test_non_status_turn_falls_through(self):
        from core.voice_origin import voice_turn

        with voice_turn():
            consumed, message = phone_link.try_live_phone_link_turn(
                "what is on my calendar?")
        self.assertFalse(consumed)
        self.assertIsNone(message)


# ---------------------------------------------------------------------------
# W-47 — "List my contacts" (list_contacts)
# ---------------------------------------------------------------------------

class ListContactsTests(unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)

    def _seed(self, people):
        """Seed the real contact-card store; returns the cleanup."""
        from core import skills_admin_schedules as schedules
        from core.memory import memory_files

        for person, detail in people:
            schedules.contact_card("save", person, detail)
        entries, _broken = schedules._load_contacts()
        keys = [e["_key"] for e in entries
                if e.get("person") in {p for p, _d in people}]

        def _cleanup():
            for key in keys:
                try:
                    memory_files.delete_fact("contact", key)
                except Exception:  # noqa: BLE001 — runner restores data
                    pass

        return _cleanup

    def test_lists_contacts_spoken(self):
        """'List my contacts' -> the people, spoken, in the result."""
        cleanup = self._seed([
            ("Wave4a Alpha", "phone: +44 7000 000101"),
            ("Wave4a Beta", "email: beta@example.test"),
        ])
        try:
            out = _json(_call("list_contacts", {}))
        finally:
            cleanup()
        self.assertTrue(out["ok"])
        names = [p["person"] for p in out["contacts"]]
        self.assertIn("Wave4a Alpha", names)
        self.assertIn("Wave4a Beta", names)
        by_name = {p["person"]: p["details"] for p in out["contacts"]}
        self.assertEqual(by_name["Wave4a Alpha"],
                         ["phone: +44 7000 000101"])

    def test_long_list_is_paged(self):
        """21 people -> the spoken message caps at 20 and says so;
        the result still carries all 21."""
        from core import skills_admin_schedules as schedules

        entries = [{"person": "Wave4a Page Person %02d" % i,
                    "detail": "phone: +44 7000 000%03d" % i}
                   for i in range(1, 22)]
        with mock.patch.object(
                schedules, "_load_contacts",
                return_value=(entries, 0)):
            out = _json(_call("list_contacts", {}))
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["contacts"]), 21)
        self.assertIn("and 1 more", out["message"])
        self.assertIn("ask for one person by name", out["message"])

    def test_empty_store_says_so(self):
        from core import skills_admin_schedules as schedules

        with mock.patch.object(
                schedules, "_load_contacts", return_value=([], 0)):
            out = _json(_call("list_contacts", {}))
        self.assertTrue(out["ok"])
        self.assertEqual(out["contacts"], [])
        self.assertIn("No contacts saved yet", out["message"])

    def test_list_contacts_is_a_free_read(self):
        self.assertFalse(_needs_confirmation("list_contacts", {}))
        self.assertEqual(tool_tier_static("list_contacts")[0], "T0")


# ---------------------------------------------------------------------------
# W-50 / W-51 — WhatsApp read + Telegram send (social_send)
# ---------------------------------------------------------------------------

class _SocialBase(unittest.TestCase):
    """The test_social_send isolation: tmp state file, fake
    receipts chain, fake abuse counters, module seams."""

    def setUp(self):
        injection.clear_taint(force=True)
        import core.record_family as rf
        from core import abuse_guard

        self.tmp = Path(tempfile.mkdtemp(prefix="wave4a_ss_"))
        self._orig_state_path = ss.state_path
        ss.state_path = lambda: str(self.tmp / "state.json")
        self._orig_counters_path = abuse_guard.counters_path
        abuse_guard.counters_path = lambda: self.tmp / "counters.json"
        self.captured = []
        self._orig_append = rf.append_event
        self._orig_read = rf.read_events
        rf.append_event = self._fake_append
        rf.read_events = self._fake_read
        self.opened = []
        self.screen = ""
        self._orig_reader = ss.screen_reader
        self._orig_opener = ss.url_opener
        self._orig_presser = ss.key_presser
        ss.screen_reader = lambda: (
            {"text": self.screen,
             "header_text": "\n".join(self.screen.splitlines()[:2]),
             "pane_text": self.screen} if self.screen else None)
        ss.url_opener = lambda url: self.opened.append(url) or True
        ss.key_presser = lambda: "Pressed hotkey: enter"
        self._contact_keys = []

    def tearDown(self):
        import core.record_family as rf
        from core import abuse_guard

        ss.screen_reader = self._orig_reader
        ss.url_opener = self._orig_opener
        ss.key_presser = self._orig_presser
        rf.append_event = self._orig_append
        rf.read_events = self._orig_read
        ss.state_path = self._orig_state_path
        abuse_guard.counters_path = self._orig_counters_path
        from core.memory import memory_files

        for key in self._contact_keys:
            try:
                memory_files.delete_fact("contact", key)
            except Exception:  # noqa: BLE001 — runner restores data
                pass

    def _fake_append(self, kind, data):
        self.captured.append((kind, dict(data)))
        return "evt-%d" % len(self.captured)

    def _fake_read(self, kind, limit=50):
        found = [dict(d) for k, d in self.captured if k == kind]
        return [{"data": d, "id": "evt-%d" % (i + 1), "hash": "fake"}
                for i, d in enumerate(reversed(found))][:limit]

    def _seed_contact(self, person, detail):
        from core import skills_admin_schedules as schedules

        schedules.contact_card("save", person, detail)
        entries, _broken = schedules._load_contacts()
        self._contact_keys.extend(
            e["_key"] for e in entries if e.get("person") == person)

    def _prepare(self, recipient, text, platform="whatsapp"):
        out = _result(_call("social_send", {
            "action": "prepare", "recipient": recipient,
            "text": text, "platform": platform}, approve=True))
        self.assertTrue(out.get("ok"), str(out))
        return out


class WhatsAppReadTests(_SocialBase):
    """W-50 — 'What did Mum send me on WhatsApp?' -> the recent
    messages, read aloud."""

    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        self._seed_contact("Wave4aMum", "phone: +44 7000 111111")

    def test_read_returns_recent_messages(self):
        self.screen = (
            "Wave4aMum\n+44 7000 111111\n"
            "Hey! Are we still on for lunch?\n"
            "Yes, see you at 1")
        out = _result(_call("social_send", {
            "action": "read", "recipient": "Wave4aMum",
            "platform": "whatsapp"}, approve=True))
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out["platform"], "whatsapp")
        self.assertEqual(out["recipient"], "Wave4aMum")
        self.assertIn("Are we still on for lunch?", out["thread_text"])
        self.assertIn("see you at 1", out["thread_text"])
        # The read opens the bare chat link — no text pre-filled,
        # nothing sent.
        self.assertEqual(len(self.opened), 1)
        self.assertTrue(self.opened[0].startswith(
            "https://wa.me/447000111111"))
        self.assertNotIn("text=", self.opened[0])

    def test_read_wrong_thread_refuses(self):
        self.screen = "SomeoneElse\n+44 7000 999999\nhello there"
        out = _result(_call("social_send", {
            "action": "read", "recipient": "Wave4aMum",
            "platform": "whatsapp"}, approve=True))
        self.assertFalse(out.get("ok"))
        self.assertIn("shows a different number than Wave4aMum's",
                      out["reason"])

    def test_read_unreadable_screen_refuses(self):
        self.screen = ""
        out = _result(_call("social_send", {
            "action": "read", "recipient": "Wave4aMum",
            "platform": "whatsapp"}, approve=True))
        self.assertFalse(out.get("ok"))
        self.assertIn("could not be read", out["reason"])

    def test_read_unknown_recipient_refuses(self):
        out = _result(_call("social_send", {
            "action": "read", "recipient": "Nobody Here",
            "platform": "whatsapp"}, approve=True))
        self.assertFalse(out.get("ok"))


class TelegramSendTests(_SocialBase):
    """W-51 — 'Send this to Priya on Telegram' -> sent over t.me
    (D-51: Telegram next; Messenger / Instagram deferred)."""

    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        self._seed_contact("Wave4aPriya", "phone: +91 98765 43210")

    def test_telegram_prepare_open_send_verify(self):
        draft = self._prepare("Wave4aPriya", "Hi Priya, test",
                              platform="telegram")
        self.assertEqual(draft["platform"], "telegram")
        self.assertTrue(draft["link"].startswith(
            "https://t.me/+919876543210?text="), draft["link"])
        approved = draft["text"]
        # open: the guard reads the header + the pre-filled text.
        # The recipient rides in the args so the risk ladder can
        # name the destination in the confirm ask (D-RISK-2: a T3
        # ask with no destination is refused, not asked vaguely);
        # the handler itself reads the recipient from the draft.
        self.screen = ("Wave4aPriya\n91 98765 43210\n" + approved)
        opened = _result(_call("social_send", {
            "action": "open", "recipient": "Wave4aPriya",
            "text": approved,
            "draft_id": draft["draft_id"]}, approve=True))
        self.assertTrue(opened.get("ok"), str(opened))
        self.assertEqual(opened["platform"], "telegram")
        # The opened link is the t.me link, not wa.me.
        self.assertTrue(any(u.startswith("https://t.me/")
                            for u in self.opened), self.opened)
        self.assertFalse(any(u.startswith("https://wa.me/")
                             for u in self.opened), self.opened)
        # send: VYUK's own Enter press. The exact text rides
        # along so send can re-run the guard against the approved
        # draft before pressing.
        sent = _result(_call("social_send", {
            "action": "send", "recipient": "Wave4aPriya",
            "text": approved, "draft_id": draft["draft_id"]},
            approve=True))
        self.assertTrue(sent.get("ok"), str(sent))
        # verify: the message is seen in the thread. The exact
        # text rides along, as for send.
        self.screen = "Wave4aPriya\n91 98765 43210\n" + approved
        verified = _result(_call("social_send", {
            "action": "verify", "recipient": "Wave4aPriya",
            "text": approved, "draft_id": draft["draft_id"]},
            approve=True))
        self.assertTrue(verified.get("ok"), str(verified))
        self.assertEqual(verified["outcome"], "done")
        self.assertEqual(verified["platform"], "telegram")

    def test_messenger_refuses(self):
        """D-51: Messenger is deferred — only Telegram is built.
        The refusal is the schema itself: 'messenger' is not in
        the platform enum, so the funnel refuses before the
        handler ever runs."""
        payload = _call("social_send", {
            "action": "prepare", "recipient": "Wave4aPriya",
            "text": "hi", "platform": "messenger"}, approve=True)
        self.assertEqual(payload.get("status"), "refused")
        self.assertEqual(payload.get("kind"), "validation")
        self.assertIn("whatsapp', 'telegram", payload["message"])

    def test_whatsapp_still_works(self):
        """The Telegram build did not break the WhatsApp path."""
        draft = self._prepare("Wave4aPriya", "Hi Priya, test",
                              platform="whatsapp")
        self.assertEqual(draft["platform"], "whatsapp")
        self.assertTrue(draft["link"].startswith(
            "https://wa.me/919876543210?text="), draft["link"])


# ---------------------------------------------------------------------------
# W-70 — "Connect Google" (connect_google; disconnect is W-20, reused)
# ---------------------------------------------------------------------------

def _fake_token_json():
    return json.dumps({
        "token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake-client-id",
        "client_secret": "fake-secret",
        "scopes": [],
        "expiry": "2999-01-01T00:00:00Z",
    })


class _DummyResp:
    def close(self):
        pass


class ConnectGoogleTests(unittest.TestCase):
    """W-70 — 'Connect Google' -> the sign-in flow starts, or
    'already connected'."""

    def setUp(self):
        injection.clear_taint(force=True)
        import core.config as _cfg_mod
        import core.google_services_token as _gst
        from core import audit_chain as _ac
        from core.desktop import keyring_store as _ks

        self._cfg_mod = _cfg_mod
        self._gst = _gst
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = Path(self._tmp.name)
        self._orig_data_dir = _cfg_mod.DATA_DIR
        _cfg_mod.DATA_DIR = self._tmp_path
        # The receipts store is a lazy per-process singleton whose
        # path resolves from DATA_DIR at construction: drop it
        # here so this test's funnel receipts land in the tmp dir
        # (not the real data/ file), and drop it again in
        # tearDown so the restored DATA_DIR is re-resolved — a
        # tmp-pointing singleton would strand every later funnel
        # receipt in the deleted tmp dir (this leaked into
        # test_loophole_batch5's PrivateModeStoreTests until the
        # tearDown reset was added).
        from core import tool_receipts as _tr

        self._tr = _tr
        _tr.reset_default()
        # The real keyring backend (unusable in this cell), as in
        # test_phase18_tokens: _save_token_text then takes the
        # file fallback, so the tokens exist as files.
        self._ks = _ks
        _ks.reset_backend()
        self._scan_dir = _ac.configure(data_dir=self._tmp_path)
        self._urlopen = mock.patch(
            "urllib.request.urlopen", return_value=_DummyResp())
        self._urlopen.start()

    def tearDown(self):
        from core import audit_chain as _ac

        self._urlopen.stop()
        _ac.reset_configuration()
        self._ks.reset_backend()
        self._cfg_mod.DATA_DIR = self._orig_data_dir
        self._tr.reset_default()
        self._tmp.cleanup()

    def _fake_flow(self):
        """The consent flow, faked: returns creds that grant the
        full VYUK scopes and serialise to the fake token JSON."""
        from core.google_signin import VYUK_SCOPES

        creds = mock.Mock()
        creds.to_json = lambda: _fake_token_json()
        creds.granted_scopes = list(VYUK_SCOPES)
        flow = mock.patch(
            "core.google_signin._token._run_flow",
            return_value=creds)
        config = mock.patch(
            "core.google_signin.client_config",
            return_value={"installed": {"client_id": "fake"}})
        return flow, config

    def test_connect_is_confirm_gated_t2(self):
        self.assertTrue(_needs_confirmation("connect_google", {}))
        self.assertEqual(tool_tier_static("connect_google")[0], "T2")

    def test_connect_without_approval_runs_nothing(self):
        payload = _call("connect_google", {})
        self.assertNotEqual(payload.get("status"), "success")
        self.assertFalse(
            (self._tmp_path / "google_token.json").exists())
        self.assertFalse(
            (self._tmp_path / "gemini_token.json").exists())

    def test_connect_with_approval_runs_flow(self):
        flow, config = self._fake_flow()
        with flow, config:
            speech = _result(_call("connect_google", {}, approve=True))
        self.assertIn("connected", speech.lower())
        self.assertTrue(
            (self._tmp_path / "google_token.json").exists())
        self.assertTrue(
            (self._tmp_path / "gemini_token.json").exists())

    def test_already_connected_names_no_replacement(self):
        """Already signed in -> 'already connected', and the flow
        is never started (voice connect never silently replaces
        an account)."""
        for name in ("google_token.json", "gemini_token.json"):
            self._gst._save_token_text(_fake_token_json(), name)
        flow = mock.patch(
            "core.google_signin._token._run_flow",
            side_effect=AssertionError("flow must not run"))
        config = mock.patch(
            "core.google_signin.client_config",
            return_value={"installed": {"client_id": "fake"}})
        with flow, config:
            speech = _result(_call("connect_google", {}, approve=True))
        self.assertIn("already connected", speech.lower())
        self.assertIn("disconnect Google first", speech)

    def test_connect_then_disconnect_pair(self):
        """W-20 reused, not duplicated: connect, then disconnect
        through the existing tool, leaves no trace."""
        flow, config = self._fake_flow()
        with flow, config:
            _result(_call("connect_google", {}, approve=True))
        speech = _result(_call("disconnect_google", {}, approve=True))
        self.assertIn("Disconnected.", speech)
        self.assertFalse(
            (self._tmp_path / "google_token.json").exists())
        self.assertFalse(
            (self._tmp_path / "gemini_token.json").exists())


if __name__ == "__main__":
    unittest.main()
