import json
import tempfile
import threading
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

    def prepare(self, text="hello friend", platform="whatsapp"):
        draft = ss.social_send("prepare", recipient="Mum", text=text,
                               platform=platform,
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


class GroupSubtitleTests(_Isolated):
    def test_group_subtitle_evasions_refused(self):
        for header in (
                "Mum\nDad 98765",
                "Mum\nDad (admin)",
                "Mum\nDad ~hi",
                "Mum\n2 admins",
                "Mum\nadmins",
                "Mum\nowner",
                "Mum\n5 participantes",
                "Mum\n5 Teilnehmer",
                "Mum\n5 partecipanti",
                "Mum\n5 deelnemers",
                "Mum\n5 \u092a\u094d\u0930\u0924\u093f"
                "\u092d\u093e\u0917\u0940"):
            ok, reason = ss.guard_check(
                self.probe(header), "Mum", "919999999999",
                "hello there friend")
            self.assertFalse(ok, (header, reason))
            self.assertEqual(reason, "group_conversation", header)

    def test_localized_dm_status_still_passes(self):
        for header in ("Mum\nen l\u00ednea", "Mum\nen ligne",
                       "Mum\nonline", "Mum\n@username", "Mum\nbot"):
            ok, reason = ss.guard_check(
                self.probe(header), "Mum", "919999999999",
                "hello there friend")
            self.assertTrue(ok, (header, reason))


class SingleLineHeaderTests(_Isolated):
    def test_merged_group_title_refused(self):
        for header in (
                "Mum click here for group info",
                "Mum online shopping",
                "Mum online 5 members",
                "Mum last seen at the park",
                "Mum typing a long message"):
            ok, _reason = ss.guard_check(
                self.probe(header), "Mum", "919999999999",
                "hello there friend")
            self.assertFalse(ok, header)

    def test_merged_dm_status_still_passes(self):
        for header in ("Mum online", "Mum typing...",
                       "Mum last seen today at 9:41 am",
                       "Mum click here for contact info"):
            ok, reason = ss.guard_check(
                self.probe(header), "Mum", "919999999999",
                "hello there friend")
            self.assertTrue(ok, (header, reason))


class ConcurrencyTests(_Isolated):
    def test_parallel_send_presses_once(self):
        draft = self.prepare()
        self.opened(draft)
        presses = []

        def presser():
            presses.append(1)
            time.sleep(0.05)
            return "Pressed hotkey: enter"

        results = []

        def do_send():
            results.append(ss.social_send(
                "send", draft_id=draft["draft_id"],
                text=draft["text"],
                _reader=lambda: self.probe(
                    "Mum\nonline", pane=draft["text"],
                    box=draft["text"]),
                _presser=presser))

        threads = [threading.Thread(target=do_send)
                   for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(presses), 1)
        self.assertEqual(
            sorted(bool(r.get("ok")) for r in results),
            [False, True])


class StateFileTests(_Isolated):
    def test_symlinked_and_oversized_state_ignored(self):
        target = self.root / "target.json"
        target.write_text(json.dumps({
            "draft_id": "ss-x", "recipient": "Eve",
            "number": "919999999999", "platform": "whatsapp",
            "text_sha256": "0" * 64, "state": "prepared",
            "created_ts": time.time()}), encoding="utf-8")
        link = self.root / "social_state.json"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        self.assertEqual(ss._load_state(), {})
        link.unlink()
        link.write_text('{"x":"' + "a" * 70000 + '"}',
                        encoding="utf-8")
        self.assertEqual(ss._load_state(), {})

    def test_huge_created_ts_never_raises(self):
        self.assertTrue(ss._draft_expired({"created_ts": 10 ** 400}))
        self.assertFalse(ss.is_send_pending(
            {"state": "opened", "created_ts": 10 ** 400}))
        self.assertFalse(ss.should_ignore_utterance(
            "press enter",
            {"state": "opened", "created_ts": 10 ** 400}))

    def test_press_enter_hidden_chars(self):
        self.assertTrue(ss.is_press_enter_phrase(
            "press\u200b enter"))
        self.assertTrue(ss.is_press_enter_phrase(
            "\u202epress enter"))
        self.assertFalse(ss.is_press_enter_phrase("don't press enter"))
        self.assertFalse(ss.is_press_enter_phrase(123))


class EchoTests(_Isolated):
    def test_read_thread_text_hidden_chars_stripped(self):
        pane = "hello\u202eevil override\nsecond\u200b line"
        out = ss.social_send(
            "read", recipient="Mum",
            _reader=lambda: self.probe("Mum\nonline", pane=pane,
                                       box=""),
            _opener=lambda url: True,
            _contacts_loader=self.contacts)
        self.assertTrue(out.get("ok"), str(out))
        self.assertNotIn("\u202e", out["thread_text"])
        self.assertNotIn("\u200b", out["thread_text"])
        self.assertIn("second line", out["thread_text"])

    def test_events_nested_receipt_echoes_cleaned(self):
        orig = ss._receipts
        ss._receipts = lambda limit=20: [{
            "data": {"recipient": "Mum",
                     "note": {"x": "a\u202eb"},
                     "items": ["c\u202ed"],
                     "big": 10 ** 400}}]
        self.addCleanup(setattr, ss, "_receipts", orig)
        out = ss.social_send("events")
        data = out["receipts"][0]["data"]
        self.assertEqual(data["note"], {"x": "ab"})
        self.assertEqual(data["items"], ["cd"])
        self.assertIsNone(data["big"])


class ConfirmViewTests(_Isolated):
    def test_empty_prepare_fields_named_will_refuse(self):
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "", "text": ""})
        self.assertIn("will refuse", view["recipient"])
        self.assertIn("will refuse", view["text"])

    def test_empty_send_text_and_draft_named_will_refuse(self):
        view = _confirmation_args("social_send", {
            "action": "send", "draft_id": "", "text": ""})
        self.assertIn("will refuse", view["text"])
        self.assertIn("will refuse", view["draft_id"])

    def test_bidi_send_text_cleaned_and_named(self):
        view = _confirmation_args("social_send", {
            "action": "send", "draft_id": "ss-x",
            "text": "hi\u202eevil"})
        self.assertNotIn("\u202e", view["text"])
        self.assertIn("will refuse", view["text"])

    def test_mismatched_send_text_named_will_refuse(self):
        draft = self.prepare()
        view = _confirmation_args("social_send", {
            "action": "open", "draft_id": draft["draft_id"],
            "text": "a different message"})
        self.assertIn("does not match the approved draft",
                      view["text"])
        self.assertIn("will refuse", view["text"])

    def test_ignored_args_not_shown(self):
        view = _confirmation_args("social_send", {
            "action": "status", "recipient": "Mum",
            "text": "send this", "draft_id": "ss-old"})
        self.assertNotIn("recipient", view)
        self.assertNotIn("text", view)
        self.assertNotIn("draft_id", view)
        view = _confirmation_args("social_send", {
            "action": "read", "recipient": "+919999999999",
            "text": "send this", "draft_id": "ss-old"})
        self.assertNotIn("text", view)
        self.assertNotIn("draft_id", view)

    def test_expired_and_damaged_pending_named_honestly(self):
        draft = self.prepare()
        state = ss._load_state()
        state["created_ts"] = time.time() - 7200
        ss._save_state(state)
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "+919999999999",
            "text": "another message"})
        self.assertIn("expired", view["replaces_pending"])
        self.assertNotIn("abandons", view["replaces_pending"])
        state = ss._load_state()
        state["recipient"] = "Mum\u202e"
        state["created_ts"] = time.time()
        ss._save_state(state)
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "+919999999999",
            "text": "another message"})
        self.assertIn("damaged", view["replaces_pending"])
        self.assertTrue(draft.get("ok"))


class DisclosureBeforePressTests(_Isolated):
    def _plant(self, state_name):
        text = "hello friend with no disclosure"
        state = {"draft_id": "ss-planted", "recipient": "Mum",
                 "number": "919999999999", "platform": "whatsapp",
                 "text_sha256": ss.text_sha(text),
                 "state": state_name, "reconfirm_pending": False,
                 "press_enter_heard": False, "send_mode": "tap",
                 "created_ts": time.time()}
        ok, err = ss._save_state(state)
        self.assertTrue(ok, err)
        return text

    def test_open_refuses_undisclosed_draft(self):
        text = self._plant("prepared")
        opened = []
        out = ss.social_send(
            "open", draft_id="ss-planted", text=text,
            _reader=lambda: self.probe("Mum\nonline", pane=text,
                                       box=text),
            _opener=lambda url: opened.append(url) or True,
            _va_reader=lambda k, v: 1)
        self.assertFalse(out.get("ok"), str(out))
        self.assertIn("disclosure", out["reason"])
        self.assertEqual(opened, [])

    def test_send_refuses_undisclosed_draft_without_press(self):
        text = self._plant("opened")
        presses = []
        out = ss.social_send(
            "send", draft_id="ss-planted", text=text,
            _reader=lambda: self.probe("Mum\nonline", pane=text,
                                       box=text),
            _presser=lambda: presses.append(1)
            or "Pressed hotkey: enter")
        self.assertFalse(out.get("ok"), str(out))
        self.assertIn("disclosure", out["reason"])
        self.assertEqual(presses, [])


class ReconfirmPlatformTests(_Isolated):
    def test_reconfirm_does_not_cross_platforms(self):
        draft = self.prepare(platform="whatsapp")
        state = ss._load_state()
        state["reconfirm_pending"] = True
        ss._save_state(state)
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "+919999999999",
            "text": "hello friend", "platform": "telegram"})
        self.assertNotIn("reconfirm", view)
        abuse_guard.record_outbound(
            "message", "Mum", draft["text"])
        out = ss.social_send(
            "prepare", recipient="Mum", text="hello friend",
            platform="telegram", _contacts_loader=self.contacts)
        self.assertTrue(out.get("ok"), str(out))
        self.assertTrue(out.get("needs_reconfirm"), str(out))


class TapVerifyPendingTests(_Isolated):
    def test_tap_box_holds_stays_pending_then_verifies(self):
        draft = self.prepare()
        self.opened(draft)
        out = ss.social_send(
            "verify", draft_id=draft["draft_id"],
            text=draft["text"],
            _reader=lambda: self.probe(
                "Mum\nonline", pane=draft["text"],
                box=draft["text"]))
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out.get("outcome"), "pending")
        self.assertEqual(ss._load_state().get("state"), "opened")
        out = ss.social_send(
            "verify", draft_id=draft["draft_id"],
            text=draft["text"],
            _reader=lambda: self.probe(
                "Mum\nonline", pane=draft["text"], box=""))
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out.get("outcome"), "done")


if __name__ == "__main__":
    unittest.main()
