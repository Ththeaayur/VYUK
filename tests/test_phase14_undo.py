"""Phase 14f tests — funnel undo hook for irreversible voice actions.

Proves, through the real ToolRegistry.execute funnel:
- a voice-driven send_email records a non-undoable entry (recipient +
  subject only — never the message text) once the send is verified;
- a send that FAILS records nothing (no false "message sent");
- a read tool call records nothing;
- a voice-driven file write still undoes through undo_last_change;
- the "call placed" class is disclosed as cannot-undo;
- with no undo store configured, sends still work and nothing crashes.

Stdlib unittest, no GUI, no network: the Gmail service is a fake
whose send().execute() returns a canned message id (or raises).
"""

import json
import os
import tempfile
import unittest
from unittest import mock

try:
    from _budget_isolation import restore_budget, snapshot_budget
except ImportError:  # run as a package module instead of top-level
    from tests._budget_isolation import (  # type: ignore
        restore_budget, snapshot_budget)

from core import abuse_guard
from core import audit as audit_mod
from core import audit_chain as chain_mod
from core import confirm_gate
from core import failsafe as _failsafe
from core import google_services_gmail as gmail_mod
from core.resilience import resilience_gate as gate
from core import undo_completion as undo7
from core import undo_producers_p1 as prod
from core.funnel.tools_gate import _confirmation_args
from core.funnel.tools_registry import tools


def _result(payload):
    assert payload["status"] == "success", payload
    return json.loads(payload["result"])


def _fake_service(message_id="fake-mid-1", error=None):
    svc = mock.MagicMock()
    send = svc.users.return_value.messages.return_value.send
    if error is not None:
        send.return_value.execute.side_effect = error
    else:
        send.return_value.execute.return_value = {"id": message_id}
    return svc


class _Base(unittest.TestCase):
    def setUp(self):
        gate.reset_for_tests()
        prod.reset_producers_for_tests()
        try:
            _failsafe.reset()
        except Exception:  # noqa: BLE001
            pass
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        gate.configure_undo(os.path.join(self._tmp.name, "undo.json"))
        undo7.ensure_undo_completion_registered()
        # 14f-2: the audit chain is the session action log the
        # last-action resolution reads — point it at the temp dir
        # so tests never touch the real data/ chain.
        chain_mod.configure(data_dir=self._tmp.name)
        audit_mod.configure(
            path=os.path.join(self._tmp.name, "audit.jsonl"))
        confirm_gate.register_handler(None)
        self._confirm_gate = confirm_gate
        # Fresh abuse-guard counters per test: the WhatsApp tests
        # send the same message to Mum several times, and the
        # duplicate guard ("same message twice in the last hour")
        # would refuse the third prepare on a shared counters file.
        self._orig_counters_path = abuse_guard.counters_path
        # counters_path() must return a Path (the guard calls
        # .parent on it), not a string.
        from pathlib import Path as _Path
        abuse_guard.counters_path = lambda: _Path(
            self._tmp.name) / "abuse_counters.json"

    def tearDown(self):
        self._confirm_gate.register_handler(None)
        abuse_guard.counters_path = self._orig_counters_path
        gate.reset_for_tests()
        prod.reset_producers_for_tests()
        try:
            audit_mod.reset_configuration()
        except Exception:  # noqa: BLE001
            pass
        try:
            chain_mod.reset_configuration()
        except Exception:  # noqa: BLE001
            pass
        try:
            _failsafe.reset()
        except Exception:  # noqa: BLE001
            pass

    def _approve(self):
        self._confirm_gate.register_handler(lambda name, summary: True)

    def _entries(self):
        return gate.shared_undo_store()._load()


class TestSendRecordsNonUndoable(_Base):
    def test_send_email_records_non_undoable_with_target_only(self):
        self._approve()
        svc = _fake_service()
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            payload = tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": "Test subject",
                "body": "secret body text that must never be stored",
            })
        self.assertEqual(payload["status"], "success", payload)
        self.assertTrue(payload["result"].startswith("Email sent to "))
        entries = self._entries()
        self.assertEqual(len(entries), 1, entries)
        entry = entries[0]
        self.assertEqual(entry["class"], "message sent to another person")
        self.assertFalse(entry["undoable"])
        after = entry["after"]
        self.assertEqual(after.get("to"), "priya@example.com")
        self.assertEqual(after.get("subject"), "Test subject")
        self.assertNotIn("body", after)
        self.assertNotIn("secret body text", json.dumps(entry))

    def test_failed_send_records_nothing(self):
        # D-A38: a send that fails must not leave a "message sent"
        # record — the store must never claim an act that did not
        # happen (10b honesty at source).
        self._approve()
        svc = _fake_service(error=RuntimeError("boom"))
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            payload = tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": "Test subject",
                "body": "never sent",
            })
        # The failure is reported, not hidden: outcome_failed rides
        # as success + outcome_verified False, never as a bare
        # success payload.
        self.assertEqual(payload["status"], "success", payload)
        self.assertFalse(payload.get("outcome_verified", True))
        self.assertEqual(self._entries(), [])

    def test_read_tool_records_nothing(self):
        self._approve()
        payload = tools.execute("undo_status", {})
        self.assertEqual(payload["status"], "success", payload)
        self.assertEqual(self._entries(), [])

    def test_send_without_store_configured_still_sends(self):
        gate.reset_for_tests()
        undo7.ensure_undo_completion_registered()
        self._approve()
        svc = _fake_service()
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            payload = tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": "Test subject",
                "body": "hello",
            })
        self.assertEqual(payload["status"], "success", payload)
        self.assertTrue(payload["result"].startswith("Email sent to "))


class TestWhatsAppVerifyRecordsNonUndoable(_Base):
    """Phase 14b (D-A46): the funnel hook's dict path — a
    social_send verify that returns outcome "done" records the
    same non-undoable class as send_email (target only, never
    the message text). The record lands at verify-done (D-A38),
    never at the press."""

    def setUp(self):
        super().setUp()
        # The EffectLedger lives under the resilience wiring, not
        # the undo store — configure it, as TestEffectLedger does,
        # so the replay test exercises the real ledger.
        gate.configure_resilience(self._tmp.name)
        from core import social_send as _ss
        self._ss = _ss
        self._orig_state_path = _ss.state_path
        _ss.state_path = lambda: os.path.join(
            self._tmp.name, "ss_state.json")
        self._orig_screen_reader = _ss.screen_reader
        # The thread read-back must show the APPROVED (disclosed)
        # text — verify checks the thread contains it.
        _self = self
        _ss.screen_reader = lambda: {
            "text": "Mum " + getattr(_self, "_approved_text",
                                     "hello Mum, test"),
            "header_text": "Mum",
            "pane_text": "Mum " + getattr(
                _self, "_approved_text", "hello Mum, test")}
        self.addCleanup(self._restore_ss)

    def _restore_ss(self):
        self._ss.state_path = self._orig_state_path
        self._ss.screen_reader = self._orig_screen_reader

    def _loader(self):
        return [("Mum", "phone: +91 98765 43210")]

    def _drive_to_sent(self):
        # Merged tree (Phase 19 D4): prepare composes the disclosure
        # into the approved text, so open/send/verify must pass the
        # APPROVED (disclosed) text — the draft hash covers it.
        ss = self._ss
        out = ss.social_send(
            "prepare", recipient="Mum", text="hello Mum, test",
            _contacts_loader=self._loader)
        assert out.get("ok"), out
        draft = out["draft_id"]
        approved = out["text"]
        self._approved_text = approved
        screen = {"text": "Mum +91 98765 43210 " + approved,
                  "header_text": "Mum +91 98765 43210",
                  "pane_text": "Mum " + approved}
        opened = ss.social_send(
            "open", text=approved, draft_id=draft,
            _reader=lambda: screen,
            _opener=lambda url: True,
            _va_reader=lambda _k, _v: 3)
        assert opened.get("ok"), opened
        sent = ss.social_send(
            "send", text=approved, draft_id=draft,
            _reader=lambda: screen,
            _presser=lambda: "Pressed hotkey: enter")
        assert sent.get("ok"), sent
        return draft

    def test_verify_done_records_non_undoable_with_target_only(self):
        self._approve()
        draft = self._drive_to_sent()
        payload = tools.execute("social_send", {
            "action": "verify",
            "recipient": "Mum",
            "text": self._approved_text,
            "draft_id": draft,
        })
        self.assertEqual(payload["status"], "success", payload)
        self.assertEqual(payload["result"].get("outcome"), "done")
        entries = self._entries()
        self.assertEqual(len(entries), 1, entries)
        entry = entries[0]
        self.assertEqual(entry["class"], "message sent to another person")
        self.assertFalse(entry["undoable"])
        self.assertEqual(entry["after"],
                         {"to": "Mum", "platform": "whatsapp"})
        self.assertNotIn("hello Mum, test", json.dumps(entry))

    def test_verify_unverified_records_nothing(self):
        self._approve()
        draft = self._drive_to_sent()
        self._ss.screen_reader = lambda: {
            "text": "Mum something else", "header_text": "Mum",
            "pane_text": "Mum something else"}
        payload = tools.execute("social_send", {
            "action": "verify",
            "recipient": "Mum",
            "text": self._approved_text,
            "draft_id": draft,
        })
        self.assertEqual(payload["status"], "success", payload)
        self.assertEqual(payload["result"].get("outcome"),
                         "unverified")
        self.assertEqual(self._entries(), [])

    def test_retried_verify_returns_the_prior_done_without_resending(self):
        # D-A39 via the dict path: killed after verify-done, the
        # resume re-runs verify; the state is already cleared,
        # so the ledger returns the prior done with the replay
        # note instead of dispatching (which would fail "no send
        # is open").
        self._approve()
        draft = self._drive_to_sent()
        first = tools.execute("social_send", {
            "action": "verify",
            "recipient": "Mum",
            "text": self._approved_text,
            "draft_id": draft,
        })
        self.assertEqual(first["result"].get("outcome"), "done")
        self.assertEqual(len(self._entries()), 1)
        second = tools.execute("social_send", {
            "action": "verify",
            "recipient": "Mum",
            "text": self._approved_text,
            "draft_id": draft,
        })
        self.assertEqual(second["status"], "success", second)
        self.assertIn("Already sent", str(second["result"]))
        self.assertEqual(len(self._entries()), 1)

    def test_other_social_send_actions_record_nothing(self):
        self._approve()
        payload = tools.execute(
            "social_send", {"action": "status", "recipient": "Mum"})
        self.assertEqual(payload["status"], "success", payload)
        out = self._ss.social_send(
            "prepare", recipient="Mum", text="hello Mum, test",
            _contacts_loader=self._loader)
        self.assertTrue(out.get("ok"), out)
        payload = tools.execute("social_send", {
            "action": "send",
            "recipient": "Mum",
            "text": out["text"],
            "draft_id": "ss-none",
        })
        self.assertEqual(payload["status"], "success", payload)
        self.assertEqual(self._entries(), [])


class TestCallPlacedClass(_Base):
    def test_call_placed_is_disclosed_as_cannot_undo(self):
        disclosure = undo7.cannot_undo_disclosure()
        classes = [entry["class"] for entry in disclosure["cannot_undo"]]
        self.assertIn("call placed", classes)
        entry = [e for e in disclosure["cannot_undo"]
                 if e["class"] == "call placed"][0]
        self.assertTrue(entry["reason"])


class TestUndoThatAfterSend(_Base):
    def test_undo_that_after_send_refuses_with_reason(self):
        self._approve()
        svc = _fake_service()
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": "Test subject",
                "body": "hello",
            })
        payload = tools.execute("undo_last_change", {})
        self.assertEqual(payload["status"], "success", payload)
        result = _result(payload)
        self.assertFalse(result["undone"])
        # 14f-2: the refusal names the last action and offers the
        # real alternative; there is no skipped_non_undoable list
        # any more, because the gate is never asked to fall through
        # to an older record.
        self.assertEqual(
            result["last_action"]["class"],
            "message sent to another person")
        self.assertIn("priya@example.com", result["reason"])
        self.assertIn("correction", result["reason"])

    def test_undo_that_after_file_write_restores(self):
        self._approve()
        path = os.path.join(self._tmp.name, "note.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("before")
        payload = tools.execute("write_file", {
            "filepath": path, "content": "after"})
        self.assertEqual(payload["status"], "success", payload)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "after")
        payload = tools.execute("undo_last_change", {})
        self.assertEqual(payload["status"], "success", payload)
        result = _result(payload)
        self.assertTrue(result["undone"], result)
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "before")


class TestLastActionResolution(_Base):
    """14f-2 (C-14f-3): "undo that" resolves to the last ACTION."""

    def _send(self, subject="Test subject"):
        svc = _fake_service()
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            payload = tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": subject,
                "body": "hello",
            })
        self.assertEqual(payload["status"], "success", payload)
        return payload

    def _write(self, content="after"):
        path = os.path.join(self._tmp.name, "note.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("before")
        payload = tools.execute("write_file", {
            "filepath": path, "content": content})
        self.assertEqual(payload["status"], "success", payload)
        return path

    def _undo(self):
        payload = tools.execute("undo_last_change", {})
        self.assertEqual(payload["status"], "success", payload)
        return _result(payload)

    def test_undo_after_send_refuses_names_send_and_offers_correction(self):
        self._approve()
        self._send()
        result = self._undo()
        self.assertFalse(result["undone"])
        self.assertEqual(
            result["last_action"]["class"],
            "message sent to another person")
        self.assertIn("priya@example.com", result["reason"])
        self.assertIn("correction", result["reason"])
        self.assertIn("correction", result.get("alternative") or "")

    def test_undo_after_send_does_not_undo_older_file_write(self):
        # The plan's core case: "undo that" after a send must NOT
        # fall through and silently undo the older file write.
        self._approve()
        path = self._write()
        self._send()
        result = self._undo()
        self.assertFalse(result["undone"])
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "after")

    def test_undo_after_file_write_names_the_write_and_restores(self):
        self._approve()
        path = self._write()
        result = self._undo()
        self.assertTrue(result["undone"], result)
        self.assertEqual(result["last_action"]["tool"], "write_file")
        self.assertIn("note.txt", result["last_action"]["target"])
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "before")

    def test_undo_with_no_actions_says_so(self):
        self._approve()
        result = self._undo()
        self.assertFalse(result["undone"])
        self.assertIn("no recorded action", result["reason"])

    def test_undo_after_failed_send_says_it_did_not_go_through(self):
        self._approve()
        svc = _fake_service(error=RuntimeError("boom"))
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": "Test subject",
                "body": "never sent",
            })
        result = self._undo()
        self.assertFalse(result["undone"])
        self.assertEqual(
            result["last_action"]["class"],
            "message sent to another person")
        self.assertIn("didn't go through", result["reason"])

    def test_undo_after_refused_send_says_it_was_not_confirmed(self):
        def _handler(name, summary):
            return name != "send_email"
        self._confirm_gate.register_handler(_handler)
        tools.execute("send_email", {
            "to": "priya@example.com",
            "subject": "Test subject",
            "body": "never sent",
        })
        self._approve()
        result = self._undo()
        self.assertFalse(result["undone"])
        self.assertIn("not confirmed", result["reason"])


class TestAuditRender(_Base):
    """14f-2 (C-14f-4): "what did you just do?" is a read join."""

    def test_undo_status_joins_recent_actions(self):
        self._approve()
        path = os.path.join(self._tmp.name, "note.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("before")
        tools.execute("write_file", {"filepath": path, "content": "after"})
        svc = _fake_service()
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": "Test subject",
                "body": "secret body text that must never be rendered",
            })
        status = undo7.undo_status()
        self.assertTrue(status["ok"])
        recent = status["recent_actions"]
        self.assertEqual(
            [entry["action"] for entry in recent],
            ["send_email", "write_file"])
        send = recent[0]
        for key in ("ts", "action", "target", "outcome", "undoable"):
            self.assertIn(key, send)
        self.assertEqual(send["target"],
                         "to priya@example.com — 'Test subject'")
        self.assertEqual(send["outcome"], "completed")
        self.assertIs(send["undoable"], False)
        self.assertTrue(send["undo_reason"])
        write = recent[1]
        self.assertEqual(write["target"], path)
        self.assertIs(write["undoable"], True)
        self.assertNotIn("secret body text", json.dumps(status))


class TestEffectLedger(_Base):
    """14f-2: a retried send never double-sends (one key, one effect)."""

    def setUp(self):
        super().setUp()
        gate.configure_resilience(self._tmp.name)

    def test_retried_send_never_double_sends(self):
        self._approve()
        svc = _fake_service()
        send_mock = svc.users.return_value.messages.return_value.send
        args = {"to": "priya@example.com",
                "subject": "Test subject", "body": "hello"}
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            first = tools.execute("send_email", args)
            second = tools.execute("send_email", args)
        self.assertEqual(first["status"], "success", first)
        self.assertEqual(second["status"], "success", second)
        self.assertEqual(send_mock.call_count, 1)
        self.assertIn("Already sent", second["result"])
        self.assertIn("fake-mid-1", second["result"])
        # One send, one undo record — the replay records nothing new.
        self.assertEqual(len(self._entries()), 1)

    def test_different_send_sends_again(self):
        self._approve()
        svc = _fake_service()
        send_mock = svc.users.return_value.messages.return_value.send
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": "One", "body": "hello"})
            tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": "Two", "body": "hello"})
        self.assertEqual(send_mock.call_count, 2)
        self.assertEqual(len(self._entries()), 2)


class TestUndoConfirmNamesAction(_Base):
    """14f-2 (C-14f-3): the undo confirmation names the action."""

    def test_confirmation_view_names_last_action(self):
        self._approve()
        path = os.path.join(self._tmp.name, "note.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("before")
        tools.execute("write_file", {"filepath": path, "content": "after"})
        view = _confirmation_args("undo_last_change", {})
        self.assertIn("note.txt", view.get("undoing", ""))
        svc = _fake_service()
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            tools.execute("send_email", {
                "to": "priya@example.com",
                "subject": "Test subject", "body": "hello"})
        view = _confirmation_args("undo_last_change", {})
        self.assertIn("priya@example.com", view.get("undoing", ""))
        self.assertIn("cannot be taken back",
                      view.get("undoing", ""))


if __name__ == "__main__":
    unittest.main()
