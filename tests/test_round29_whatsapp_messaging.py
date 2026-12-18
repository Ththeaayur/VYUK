import tempfile
import unittest
from pathlib import Path

from core import abuse_guard
from core import social_send as ss
from core.confirm_gate import summarize_args
from core.funnel.tools_gate import _confirmation_args


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        orig_counters = abuse_guard.counters_path
        abuse_guard.counters_path = lambda: root / "counters.json"
        self.addCleanup(
            setattr, abuse_guard, "counters_path", orig_counters)
        orig_state = ss.state_path
        ss.state_path = lambda: root / "social_state.json"
        self.addCleanup(setattr, ss, "state_path", orig_state)
        self.contacts = lambda: [("Mum", "phone: +91 99999 99999")]

    def probe(self, header, pane="hello there friend", box=None):
        out = {"text": header + " " + pane,
               "header_text": header, "pane_text": pane}
        if box is not None:
            out["box_text"] = box
        return out


class GroupGuardTests(_Isolated):
    def test_subscriber_count_with_suffix_refused(self):
        for header in ("Mum\n12.5K subscribers",
                       "Mum\n1,234 subscribers",
                       "Mum\n2M members"):
            ok, reason = ss.guard_check(
                self.probe(header), "Mum", "919999999999",
                "hello there friend")
            self.assertFalse(ok, header)
            self.assertEqual(reason, "group_conversation")

    def test_two_name_participant_list_refused(self):
        ok, reason = ss.guard_check(
            self.probe("Mum\nMum, Dad"), "Mum", "919999999999",
            "hello there friend")
        self.assertFalse(ok)
        self.assertEqual(reason, "group_conversation")

    def test_direct_status_with_comma_still_passes(self):
        ok, reason = ss.guard_check(
            self.probe("Mum\nlast seen today, 9:41 pm"),
            "Mum", "919999999999", "hello there friend")
        self.assertTrue(ok, reason)


class BoxGeometryTests(_Isolated):
    def test_history_copy_does_not_satisfy_box(self):
        ok, reason = ss.guard_check(
            self.probe("Mum\nonline",
                       pane="old message hello there friend",
                       box="Type a message"),
            "Mum", "919999999999", "hello there friend")
        self.assertFalse(ok)
        self.assertEqual(reason, "box_mismatch")

    def test_empty_box_does_not_fall_back_to_pane(self):
        ok, reason = ss.guard_check(
            self.probe("Mum\nonline",
                       pane="old message hello there friend",
                       box=""),
            "Mum", "919999999999", "hello there friend")
        self.assertFalse(ok)
        self.assertEqual(reason, "box_mismatch")

    def test_box_text_extraction_uses_bottom_band(self):
        words = [
            {"text": "Mum", "left": 400, "top": 100,
             "right": 450, "bottom": 120},
            {"text": "history", "left": 400, "top": 400,
             "right": 470, "bottom": 420},
            {"text": "draft", "left": 400, "top": 900,
             "right": 450, "bottom": 920},
        ]
        box = ss.extract_box_text(words, (0, 0, 1000, 1000))
        self.assertEqual(box, "draft")


class ShapeTests(_Isolated):
    def test_non_string_text_refused(self):
        out = ss.social_send(
            "prepare", recipient="Mum", text=123,
            _contacts_loader=self.contacts)
        self.assertFalse(out.get("ok"))
        self.assertIn("must be text", out.get("reason", ""))

    def test_non_string_recipient_and_draft_refused(self):
        out = ss.social_send(
            "prepare", recipient=123, text="hi",
            _contacts_loader=self.contacts)
        self.assertFalse(out.get("ok"))
        out = ss.social_send("open", draft_id=123, text="hi")
        self.assertFalse(out.get("ok"))


class PendingReplacementTests(_Isolated):
    def test_prepare_names_replaced_open_send(self):
        draft = ss.social_send(
            "prepare", recipient="Mum", text="first message",
            _contacts_loader=self.contacts)
        self.assertTrue(draft.get("ok"), str(draft))
        probe = self.probe("Mum\nonline", pane=draft["text"])
        opened = ss.social_send(
            "open", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: probe, _opener=lambda url: True)
        self.assertTrue(opened.get("ok"), str(opened))
        draft2 = ss.social_send(
            "prepare", recipient="Mum", text="second message",
            _contacts_loader=self.contacts)
        self.assertTrue(draft2.get("ok"), str(draft2))
        self.assertEqual(
            draft2.get("replaced_pending"),
            {"recipient": "Mum", "state": "opened"})


class ConfirmViewTests(_Isolated):
    def test_prepare_view_shows_full_disclosed_text(self):
        long_text = "please bring the blue folder " * 12
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "Mum",
            "platform": "whatsapp", "text": long_text})
        self.assertEqual(view["recipient"], "Mum")
        self.assertIn(long_text.strip(), view["text"])
        summary = summarize_args(view, verbatim_keys={"text"})
        self.assertIn(long_text.strip(), summary)

    def test_send_view_names_action_and_text(self):
        view = _confirmation_args("social_send", {
            "action": "send", "draft_id": "ss-abc",
            "text": "exact words here"})
        self.assertEqual(view["action"], "send")
        self.assertEqual(view["text"], "exact words here")


class ReadAndReceiptTests(_Isolated):
    def test_read_strips_header_and_names_limits(self):
        out = ss.social_send(
            "read", recipient="Mum",
            _contacts_loader=self.contacts,
            _opener=lambda url: True,
            _reader=lambda: self.probe(
                "Mum\nonline", pane="Mum dinner at eight"))
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out["thread_text"], "dinner at eight")
        self.assertIn("not proven", out["note"])

    def test_no_media_or_search_action_exists(self):
        for action in ("send_media", "search", "attach"):
            out = ss.social_send(action, recipient="Mum")
            self.assertFalse(out.get("ok"))
            self.assertIn("unknown action", out.get("reason", ""))


if __name__ == "__main__":
    unittest.main()
