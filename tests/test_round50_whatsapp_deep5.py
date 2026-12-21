import tempfile
import time
import unittest
from pathlib import Path

from core import abuse_guard
from core import social_send as ss
from core.confirm_gate_scrub import summarize_args
from core.funnel.tools_gate import _confirmation_args


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.root = root
        orig = abuse_guard.counters_path
        abuse_guard.counters_path = lambda: root / "counters.json"
        self.addCleanup(setattr, abuse_guard, "counters_path", orig)
        orig_state = ss.state_path
        ss.state_path = lambda: root / "social_state.json"
        self.addCleanup(setattr, ss, "state_path", orig_state)
        self.contacts = lambda: [("Mum", "phone: +91 99999 99999")]

    def probe(self, header, pane="hello there friend",
              box="hello there friend"):
        return {"text": header + " " + pane, "header_text": header,
                "pane_text": pane, "box_text": box}

    def prepare(self, text="hello friend"):
        draft = ss.social_send("prepare", recipient="Mum", text=text,
                               _contacts_loader=self.contacts)
        self.assertTrue(draft.get("ok"), str(draft))
        return draft

    def opened(self, draft, va=1):
        out = ss.social_send(
            "open", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: self.probe(
                "Mum\nonline", pane=draft["text"],
                box=draft["text"]),
            _opener=lambda url: True,
            _va_reader=lambda k, v: va)
        self.assertTrue(out.get("ok"), str(out))
        return out


class VerifyBoxStillHoldsTests(_Isolated):
    def test_tap_old_copy_plus_full_box_is_pending_not_done(self):
        draft = self.prepare()
        self.opened(draft)
        pane = draft["text"] + " " + draft["text"]
        out = ss.social_send(
            "verify", draft_id=draft["draft_id"],
            text=draft["text"],
            _reader=lambda: self.probe(
                "Mum\nonline", pane=pane, box=draft["text"]))
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out.get("outcome"), "pending")
        self.assertIn("compose box still holds", out["reason"])
        self.assertEqual(ss._load_state().get("state"), "opened")

    def test_voice_confirmed_plus_full_box_is_unverified(self):
        draft = self.prepare()
        self.opened(draft, va=3)
        self.assertTrue(ss.note_press_enter_heard())
        pane = draft["text"] + " " + draft["text"]
        out = ss.social_send(
            "verify", draft_id=draft["draft_id"],
            text=draft["text"],
            _reader=lambda: self.probe(
                "Mum\nonline", pane=pane, box=draft["text"]))
        self.assertFalse(out.get("ok"), str(out))
        self.assertIn("compose box still holds", out["reason"])

    def test_tap_cleared_box_still_verifies_done(self):
        draft = self.prepare()
        self.opened(draft)
        out = ss.social_send(
            "verify", draft_id=draft["draft_id"],
            text=draft["text"],
            _reader=lambda: self.probe(
                "Mum\nonline", pane=draft["text"], box=""))
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out.get("outcome"), "done")


class GroupSubtitleTests(_Isolated):
    def test_group_subtitle_shapes_refused(self):
        for header in (
                "Mum\ntap here for group info",
                "Mum\nclick here for group info",
                "Mum\ngroup info",
                "Mum\ncreated by Dad",
                "Mum\n2 online",
                "Mum\nonline: 3",
                "Mum\nparticipants: 5",
                "Mum\nMembers: 12",
                "Mum\n5 people",
                "Mum\nbroadcast list",
                "Mum\ncommunity",
                "Mum\nannouncement group",
                "Mum\nDad Priya Ravi Sara",
                "Mum\nDad Priya"):
            ok, reason = ss.guard_check(
                self.probe(header), "Mum", "919999999999",
                "hello there friend")
            self.assertFalse(ok, header)
            self.assertEqual(reason, "group_conversation", header)

    def test_dm_subtitles_still_pass(self):
        for header in (
                "Mum\nonline",
                "Mum\ntyping...",
                "Mum\nlast seen today at 5:00 pm",
                "Mum\nBusiness account",
                "Mum\nView contact",
                "Mum\n+91 99999 99999"):
            ok, reason = ss.guard_check(
                self.probe(header), "Mum", "919999999999",
                "hello there friend")
            self.assertTrue(ok, (header, reason))


class ReadBoxStripTests(_Isolated):
    def test_unsent_compose_draft_not_read_as_thread(self):
        out = ss.social_send(
            "read", recipient="Mum",
            _reader=lambda: self.probe(
                "Mum\nonline",
                pane="dinner at eight\nunsent secret draft",
                box="unsent secret draft"),
            _opener=lambda url: True,
            _contacts_loader=self.contacts)
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out["thread_text"], "dinner at eight")


class ConfirmViewTests(_Isolated):
    def test_bad_action_and_platform_named_will_refuse(self):
        view = _confirmation_args("social_send", {
            "action": "delete", "recipient": "Mum",
            "text": "hello"})
        self.assertIn("will refuse", view["action"])
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "Mum",
            "text": "hello", "platform": "messenger"})
        self.assertIn("will refuse", view["platform"])

    def test_junk_arg_shapes_named_will_refuse(self):
        view = _confirmation_args("social_send", {
            "action": 123, "recipient": ["Mum"], "text": 456,
            "draft_id": {"x": 1}})
        for key in ("action", "recipient", "text", "draft_id"):
            self.assertIn("will refuse", view[key], key)

    def test_forbidden_and_long_text_named_will_refuse(self):
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "+919999999999",
            "text": "pay \u202e1000"})
        self.assertIn("will refuse", view["text"])
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "+919999999999",
            "text": "x" * 5000})
        self.assertIn("too long", view["text"])
        self.assertIn("will refuse", view["text"])

    def test_prepare_replacing_pending_named_in_popup(self):
        draft = self.prepare()
        self.opened(draft)
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "+919999999999",
            "text": "another message"})
        self.assertIn("abandons the pending opened send",
                      view["replaces_pending"])
        summary = summarize_args(
            view, verbatim_keys={"text", "recipient", "number",
                                 "reconfirm", "replaces_pending"})
        self.assertIn("it will not be sent", summary)

    def test_reconfirm_shown_in_full_in_summary(self):
        draft = self.prepare()
        state = ss._load_state()
        state["reconfirm_pending"] = True
        ss._save_state(state)
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "+919999999999",
            "text": "hello friend"})
        summary = summarize_args(
            view, verbatim_keys={"text", "recipient", "number",
                                 "reconfirm", "replaces_pending"})
        self.assertIn("approving this popup is the "
                      "re-confirmation", summary)
        self.assertTrue(draft.get("ok"))


class StatusShapeTests(_Isolated):
    def test_damaged_state_not_echoed_raw(self):
        ss._save_state({
            "draft_id": "ss-1\u202e" + "x" * 500,
            "recipient": "Mum\u202e\nFAKE",
            "number": "123", "platform": "evil",
            "state": "opened", "created_ts": time.time(),
            "text_sha256": "zz", "send_mode": "evil"})
        out = ss.social_send("status")
        self.assertTrue(out.get("ok"), str(out))
        self.assertIsNone(out["pending"])
        self.assertIn("damaged", out["damaged_pending"]["note"])
        self.assertNotIn("\u202e", str(out))
        self.assertNotIn("FAKE", str(out))

    def test_events_receipt_strings_cleaned(self):
        orig = ss._receipts
        ss._receipts = lambda limit=20: [
            {"data": {"recipient": "Mum\u202e\nFAKE",
                      "outcome": "done"}}]
        self.addCleanup(setattr, ss, "_receipts", orig)
        out = ss.social_send("events")
        self.assertNotIn("\u202e", str(out))
        self.assertIn("Mum FAKE", str(out))


class ResolveShapeTests(_Isolated):
    def test_junk_contact_cards_refuse_plainly(self):
        for cards in (lambda: [("Mum",)], lambda: ["Mum"],
                      lambda: [(123, "phone: +91 99999 99999")],
                      lambda: [("Mum", 123)], lambda: None,
                      lambda: "Mum"):
            name, reason = ss.resolve_recipient(
                "Mum", contacts_loader=cards)
            self.assertIsNone(name)
            self.assertTrue(reason)

    def test_decomposed_accent_header_matches(self):
        ok, reason = ss.guard_check(
            self.probe("Jose\u0301\nonline"), "José",
            "919999999999", "hello there friend")
        self.assertTrue(ok, reason)


class EchoShapeTests(_Isolated):
    def test_opener_and_presser_echoes_cleaned_and_capped(self):
        draft = self.prepare()

        def boom(url):
            raise RuntimeError("boom\u202e\nFAKE " + "x" * 500)

        out = ss.social_send(
            "open", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: self.probe("Mum\nonline"),
            _opener=boom)
        self.assertFalse(out.get("ok"))
        self.assertNotIn("\u202e", out["reason"])
        self.assertNotIn("\nFAKE", out["reason"])
        self.assertLess(len(out["reason"]), 400)
        draft = self.prepare()
        self.opened(draft)
        out = ss.social_send(
            "send", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: self.probe(
                "Mum\nonline", pane=draft["text"],
                box=draft["text"]),
            _presser=lambda: "nope\u202e\nFAKE " + "y" * 500)
        self.assertFalse(out.get("ok"))
        self.assertNotIn("\u202e", out["reason"])
        self.assertLess(len(out["reason"]), 500)


class ReconfirmShapeTests(_Isolated):
    def test_zero_reconfirm_pending_blocks_open(self):
        draft = self.prepare()
        state = ss._load_state()
        state["reconfirm_pending"] = 0
        ss._save_state(state)
        out = ss.social_send(
            "open", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: self.probe(
                "Mum\nonline", pane=draft["text"],
                box=draft["text"]),
            _opener=lambda url: True, _va_reader=lambda k, v: 1)
        self.assertFalse(out.get("ok"), str(out))
        self.assertIn("re-confirm", out["reason"])


if __name__ == "__main__":
    unittest.main()
