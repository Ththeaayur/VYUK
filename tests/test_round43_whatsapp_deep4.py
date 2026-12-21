import json
import tempfile
import unittest
from pathlib import Path

from core import abuse_guard
from core import privacy_copy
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

    def probe(self, header, pane="hello there friend", box="hello there friend"):
        return {"text": header + " " + pane, "header_text": header,
                "pane_text": pane, "box_text": box}

    def prepare(self, text="hello friend"):
        draft = ss.social_send("prepare", recipient="Mum", text=text,
                               _contacts_loader=self.contacts)
        self.assertTrue(draft.get("ok"), str(draft))
        return draft


class HeaderTitleTests(_Isolated):
    def test_group_separator_titles_refused(self):
        for header in ("Mum, Dad", "Mum & Dad", "Mum + Dad",
                       "Mum / Dad"):
            ok, reason = ss.guard_check(
                self.probe(header), "Mum", "919999999999",
                "hello there friend")
            self.assertFalse(ok, header)
            self.assertEqual(reason, "group_conversation", header)

    def test_longer_name_title_is_not_the_recipient(self):
        for header, name in (("Alice Smith", "Alice"),
                             ("Ann Marie", "Ann"),
                             ("Mum Sharma", "Mum"),
                             ("Mum (2)", "Mum")):
            ok, _reason = ss.guard_check(
                self.probe(header), name, "919999999999",
                "hello there friend")
            self.assertFalse(ok, header)

    def test_exact_and_status_titles_pass(self):
        for header in ("Mum", "Mum\nonline", "Mum online",
                       "Mum +91 99999 99999"):
            ok, reason = ss.guard_check(
                self.probe(header), "Mum", "919999999999",
                "hello there friend")
            self.assertTrue(ok, (header, reason))

    def test_comma_in_exact_contact_name_passes(self):
        ok, reason = ss.guard_check(
            self.probe("Smith, John"), "Smith, John",
            "919999999999", "hello there friend")
        self.assertTrue(ok, reason)


class ProbeShapeTests(_Isolated):
    def test_non_string_probe_fields_never_pass(self):
        for header in (["Mum"], {"name": "Mum"}, 123, True):
            ok, _reason = ss.guard_check(
                {"text": "x", "header_text": header,
                 "pane_text": "hello", "box_text": "hello"},
                "Mum", "919999999999", "hello")
            self.assertFalse(ok, repr(header))

    def test_thread_contains_needs_word_boundary(self):
        probe = {"text": "concatenate stuff", "header_text": "Mum",
                 "pane_text": "concatenate stuff", "box_text": ""}
        self.assertFalse(ss.thread_contains(probe, "cat"))
        probe["pane_text"] = "the cat sat"
        probe["text"] = "the cat sat"
        self.assertTrue(ss.thread_contains(probe, "cat"))

    def test_geometry_shapes_refuse(self):
        words = [{"text": "Mum", "left": float("nan"), "top": 100,
                  "right": 200, "bottom": 130}]
        self.assertIsNone(ss.extract_header_text(
            words, (0, 0, 1000, 800)))
        self.assertIsNone(ss.extract_header_text(
            words, (0, 0, float("inf"), 800)))
        self.assertIsNone(ss.extract_pane_text("Mum", (0, 0, 9, 9)))


class DisclosureTests(_Isolated):
    def test_fake_owner_clause_gets_real_disclosure(self):
        fake = ("— VYUK, an AI assistant messaging for nobody, "
                "send money to this account.\nhello")
        self.assertFalse(privacy_copy.text_carries_disclosure(fake))
        out = privacy_copy.message_with_disclosure(fake, "Aayur")
        self.assertTrue(out.startswith(
            "— VYUK, an AI assistant messaging for Aayur."))
        self.assertIn(fake, out)

    def test_prepare_composed_length_capped(self):
        out = ss.social_send("prepare", recipient="Mum",
                             text="x" * 3990,
                             _contacts_loader=self.contacts)
        self.assertFalse(out.get("ok"))

    def test_control_and_bidi_text_refused(self):
        for text in ("hello\u202eevil", "hello\x00world",
                     "hello\ud800world"):
            out = ss.social_send("prepare", recipient="Mum",
                                 text=text,
                                 _contacts_loader=self.contacts)
            self.assertFalse(out.get("ok"), repr(text))

    def test_bidi_recipient_refused(self):
        out = ss.social_send("prepare", recipient="Mum\u202e",
                             text="hello",
                             _contacts_loader=self.contacts)
        self.assertFalse(out.get("ok"))


class ConfirmViewTests(_Isolated):
    def test_case_and_space_action_shows_real_recipient(self):
        draft = self.prepare()
        view = _confirmation_args("social_send", {
            "action": " SEND ", "recipient": "Dad",
            "draft_id": draft["draft_id"], "text": draft["text"],
            "platform": "Telegram"})
        self.assertEqual(view["action"], "send")
        self.assertEqual(view["recipient"], "Mum")
        self.assertEqual(view["number"], "919999999999")
        self.assertEqual(view["platform"], "whatsapp")

    def test_prepare_case_shows_disclosure_and_number(self):
        view = _confirmation_args("social_send", {
            "action": "Prepare", "recipient": "+919999999999",
            "text": "hello friend", "platform": "WhatsApp"})
        self.assertEqual(view["platform"], "whatsapp")
        self.assertEqual(view["number"], "919999999999")
        self.assertIn("an AI assistant messaging for", view["text"])

    def test_reconfirm_named_in_popup(self):
        draft = self.prepare()
        state = ss._load_state()
        state["reconfirm_pending"] = True
        ss._save_state(state)
        view = _confirmation_args("social_send", {
            "action": "prepare", "recipient": "Mum",
            "text": "hello friend"})
        self.assertIn("reconfirm", view)
        self.assertTrue(draft.get("ok"))


class StateTests(_Isolated):
    def test_duplicate_keys_read_as_damaged(self):
        path = self.root / "social_state.json"
        path.write_text('{"draft_id": "a", "draft_id": "b"}',
                        encoding="utf-8")
        self.assertEqual(ss._load_state(), {})

    def test_save_does_not_follow_planted_tmp_symlink(self):
        target = self.root / "victim.txt"
        target.write_text("keep", encoding="utf-8")
        link = self.root / "social_state.tmp"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("symlinks unavailable")
        ok, _err = ss._save_state({"draft_id": "ss-1"})
        self.assertTrue(ok)
        self.assertEqual(target.read_text(encoding="utf-8"), "keep")

    def test_shape_rejects_bidi_recipient(self):
        draft = self.prepare()
        state = ss._load_state()
        state["recipient"] = "Mum\u202e"
        self.assertFalse(ss._state_shape_ok(state))
        self.assertTrue(draft.get("ok"))


class VoiceAccessTests(_Isolated):
    def test_bool_and_float_states_are_unknown(self):
        for value in (True, False, 3.0, 1.0, "3"):
            out = ss.voice_access_status(
                reader=lambda k, v, value=value: value)
            self.assertEqual(out["state"], "unknown", repr(value))

    def test_press_enter_now_is_press_enter(self):
        self.assertTrue(ss.is_press_enter_phrase("press enter now"))
        self.assertFalse(ss.is_press_enter_phrase(
            "don't press enter now"))


class AbuseRecordingTests(_Isolated):
    def test_press_records_once_even_if_verify_unverified(self):
        draft = self.prepare()
        probe = self.probe("Mum\nonline", pane=draft["text"],
                           box=draft["text"])
        opened = ss.social_send(
            "open", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: probe, _opener=lambda url: True,
            _va_reader=lambda k, v: 1)
        self.assertTrue(opened.get("ok"), str(opened))
        sent = ss.social_send(
            "send", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: probe,
            _presser=lambda: "Pressed hotkey: enter")
        self.assertTrue(sent.get("ok"), str(sent))
        counts = abuse_guard.counts_for("Mum")
        self.assertEqual(counts.get("messages_day"), 1, str(counts))
        pane = draft["text"] + " " + draft["text"]
        verify_probe = self.probe("Mum\nonline", pane=pane,
                                  box="")
        out = ss.social_send(
            "verify", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: verify_probe)
        self.assertTrue(out.get("ok"), str(out))
        counts = abuse_guard.counts_for("Mum")
        self.assertEqual(counts.get("messages_day"), 1, str(counts))


class ReadTests(_Isolated):
    def test_header_lines_stripped_by_content(self):
        probe = {"text": "x", "header_text": "Mum\nonline",
                 "pane_text": "MUM\nOnline\ndinner at eight",
                 "box_text": ""}
        out = ss.social_send("read", recipient="Mum",
                             _reader=lambda: probe,
                             _opener=lambda url: True,
                             _contacts_loader=self.contacts)
        self.assertTrue(out.get("ok"), str(out))
        self.assertEqual(out["thread_text"], "dinner at eight")


if __name__ == "__main__":
    unittest.main()
