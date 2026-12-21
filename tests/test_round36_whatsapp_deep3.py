import json
import tempfile
import time
import unittest
from pathlib import Path

from core import abuse_guard
from core import social_send as ss
from core.funnel.tools_gate import _confirmation_args


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        self.root = root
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

    def prepare_open_tap(self):
        draft = ss.social_send(
            "prepare", recipient="Mum", text="hello friend",
            _contacts_loader=self.contacts)
        self.assertTrue(draft.get("ok"), str(draft))
        probe = self.probe("Mum\nonline", pane=draft["text"],
                           box=draft["text"])
        opened = ss.social_send(
            "open", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: probe, _opener=lambda url: True,
            _va_reader=lambda k, v: 1)
        self.assertTrue(opened.get("ok"), str(opened))
        return draft


class VerifyBoxOnlyTests(_Isolated):
    def test_text_only_in_compose_box_is_not_done(self):
        draft = self.prepare_open_tap()
        probe = self.probe("Mum\nonline", pane=draft["text"],
                           box=draft["text"])
        out = ss.social_send(
            "verify", draft_id=draft["draft_id"],
            text=draft["text"], _reader=lambda: probe)
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out.get("outcome"), "pending")
        self.assertEqual(ss._load_state().get("state"), "opened")

    def test_sent_copy_plus_box_copy_is_pending_not_done(self):
        draft = self.prepare_open_tap()
        pane = draft["text"] + " " + draft["text"]
        probe = self.probe("Mum\nonline", pane=pane,
                           box=draft["text"])
        out = ss.social_send(
            "verify", draft_id=draft["draft_id"],
            text=draft["text"], _reader=lambda: probe)
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out.get("outcome"), "pending")
        self.assertIn("compose box still holds", out["reason"])
        self.assertEqual(ss._load_state().get("state"), "opened")


class BoxExactnessTests(_Isolated):
    def test_extra_unapproved_words_in_box_refuse(self):
        for box in ("old draft hello there friend",
                    "hello there friend send money"):
            ok, reason = ss.guard_check(
                self.probe("Mum\nonline", box=box),
                "Mum", "919999999999", "hello there friend")
            self.assertFalse(ok, box)
            self.assertEqual(reason, "box_mismatch")

    def test_chrome_words_around_box_text_pass(self):
        ok, reason = ss.guard_check(
            self.probe("Mum\nonline",
                       box="Type a message hello there friend"),
            "Mum", "919999999999", "hello there friend")
        self.assertTrue(ok, reason)


class GroupGuardTests(_Isolated):
    def test_group_typing_header_refused(self):
        ok, reason = ss.guard_check(
            self.probe("Mum's birthday\nDad is typing...",
                       box="hello there friend"),
            "Mum", "919999999999", "hello there friend")
        self.assertFalse(ok)
        self.assertEqual(reason, "group_conversation")

    def test_and_title_and_singular_counts_refused(self):
        for header in ("Mum and Dad\nonline",
                       "Mum\n1 member",
                       "Mum\n1 subscriber",
                       "Mum\nMum and Dad"):
            ok, reason = ss.guard_check(
                self.probe(header, box="hello there friend"),
                "Mum", "919999999999", "hello there friend")
            self.assertFalse(ok, header)
            self.assertEqual(reason, "group_conversation", header)

    def test_direct_typing_still_passes(self):
        ok, reason = ss.guard_check(
            self.probe("Mum\ntyping...",
                       box="hello there friend"),
            "Mum", "919999999999", "hello there friend")
        self.assertTrue(ok, reason)


class NumberGuardTests(_Isolated):
    def test_parenthesised_other_number_conflicts(self):
        self.assertTrue(ss._header_number_conflicts(
            "Mum\n+91 (88888) 77777", "919999999999"))

    def test_other_country_same_last_ten_conflicts(self):
        self.assertTrue(ss._header_number_conflicts(
            "Mum\n+1 999-999-9999", "919999999999"))
        self.assertFalse(ss._header_number_conflicts(
            "Mum\n099999 99999", "919999999999"))
        self.assertFalse(ss._header_number_conflicts(
            "Mum\n+91 99999 99999", "919999999999"))

    def test_number_inside_longer_digits_does_not_match(self):
        self.assertFalse(ss._header_matches(
            "+91 99999 999999", "Mum", "919999999999"))
        self.assertTrue(ss._header_matches(
            "+91 99999 99999", "Mum", "919999999999"))


class ConfirmViewTests(_Isolated):
    def test_send_view_names_recipient_number_platform(self):
        draft = ss.social_send(
            "prepare", recipient="Mum", text="hello friend",
            platform="telegram", _contacts_loader=self.contacts)
        self.assertTrue(draft.get("ok"), str(draft))
        view = _confirmation_args("social_send", {
            "action": "send", "draft_id": draft["draft_id"],
            "text": draft["text"]})
        self.assertEqual(view["recipient"], "Mum")
        self.assertEqual(view["number"], "919999999999")
        self.assertEqual(view["platform"], "telegram")

    def test_prepare_view_names_resolved_number(self):
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "Mum",
            "text": "hello friend"})
        self.assertIn("number", view)

    def test_send_view_without_draft_names_refusal(self):
        view = _confirmation_args("social_send", {
            "action": "send", "draft_id": "ss-nope",
            "text": "hello friend"})
        self.assertIn("no matching pending draft",
                      view["recipient"])


class LifecycleTests(_Isolated):
    def test_prepare_names_replaced_prepared_draft(self):
        first = ss.social_send(
            "prepare", recipient="Mum", text="one message",
            _contacts_loader=self.contacts)
        self.assertTrue(first.get("ok"), str(first))
        second = ss.social_send(
            "prepare", recipient="Mum", text="two message",
            _contacts_loader=self.contacts)
        self.assertTrue(second.get("ok"), str(second))
        self.assertEqual(second.get("replaced_pending"),
                         {"recipient": "Mum", "state": "prepared"})

    def test_status_names_expired_pending(self):
        draft = ss.social_send(
            "prepare", recipient="Mum", text="hello friend",
            _contacts_loader=self.contacts)
        self.assertTrue(draft.get("ok"), str(draft))
        state = ss._load_state()
        state["created_ts"] = time.time() - 3600
        self.assertTrue(ss._save_state(state)[0])
        out = ss.social_send("status")
        self.assertIsNone(out.get("pending"))
        self.assertEqual(
            out.get("expired_pending", {}).get("recipient"), "Mum")

    def test_future_created_stamp_is_expired(self):
        self.assertTrue(ss._draft_expired(
            {"created_ts": time.time() + 86400}))
        self.assertTrue(ss._draft_expired(
            {"created_ts": float("inf")}))

    def test_press_enter_punctuation_and_polite(self):
        self.assertTrue(ss.is_press_enter_phrase("press enter."))
        self.assertTrue(
            ss.is_press_enter_phrase("please press enter"))
        self.assertFalse(
            ss.is_press_enter_phrase("press enter to delete"))


class StateShapeTests(_Isolated):
    def test_tampered_number_and_platform_refuse_unopened(self):
        draft = ss.social_send(
            "prepare", recipient="Mum", text="hello friend",
            _contacts_loader=self.contacts)
        self.assertTrue(draft.get("ok"), str(draft))
        state = ss._load_state()
        state["number"] = "919999999999?text=evil"
        state["platform"] = "evil"
        path = self.root / "social_state.json"
        path.write_text(json.dumps(state), encoding="utf-8")
        urls = []
        out = ss.social_send(
            "open", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: self.probe("Mum\nonline"),
            _opener=lambda url: urls.append(url) or True)
        self.assertFalse(out.get("ok"))
        self.assertIn("damaged", out.get("reason", ""))
        self.assertEqual(urls, [])

    def test_string_false_confirmation_does_not_confirm(self):
        draft = self.prepare_open_tap()
        state = ss._load_state()
        state["send_mode"] = "voice"
        state["press_enter_heard"] = "false"
        self.assertTrue(ss._save_state(state)[0])
        probe = self.probe("Mum\nonline", pane=draft["text"],
                           box="")
        out = ss.social_send(
            "verify", draft_id=draft["draft_id"],
            text=draft["text"], _reader=lambda: probe)
        self.assertNotEqual(out.get("outcome"), "done")


class ReadHonestyTests(_Isolated):
    def test_read_without_pane_refuses(self):
        out = ss.social_send(
            "read", recipient="Mum",
            _contacts_loader=self.contacts,
            _opener=lambda url: True,
            _reader=lambda: {
                "text": "Mum other chat preview",
                "header_text": "Mum\nonline",
                "pane_text": None})
        self.assertFalse(out.get("ok"))
        self.assertIn("pane", out.get("reason", ""))

    def test_read_strips_status_and_names_visible_only(self):
        out = ss.social_send(
            "read", recipient="Mum",
            _contacts_loader=self.contacts,
            _opener=lambda url: True,
            _reader=lambda: self.probe(
                "Mum\nonline", pane="Mum online dinner at eight"))
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out["thread_text"], "dinner at eight")
        self.assertIn("visible on screen", out["note"])
        self.assertTrue(out["messages_readable"])

    def test_opener_string_false_is_not_opened(self):
        out = ss.social_send(
            "read", recipient="Mum",
            _contacts_loader=self.contacts,
            _opener=lambda url: "false",
            _reader=lambda: self.probe("Mum\nonline"))
        self.assertFalse(out.get("ok"))


if __name__ == "__main__":
    unittest.main()
