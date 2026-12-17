"""Batch 5 proofs for audit findings F-11 and F-14.

F-11: the feedback loop ends somewhere real. A filed report lists
on the Settings feedback card, previews as the exact text that
would be sent, approves in place, and only then opens an email
draft addressed to the support inbox with that text as the body
or exports that same text to a file. The toggle says recording,
not sending. The report-a-problem mailto carries the support
recipient.

F-14: the Google sign-in gate is driven by release state. The
shipped Testing state keeps sign-in open for approved test users
and says so on the page, with how to be added and the roughly
7-day re-sign-in; published drops the notices; closed offers no
consent.
"""

import os
import pathlib
import sys
import tempfile
import types as _types_mod
import unittest
from types import SimpleNamespace
from unittest import mock
from urllib.parse import unquote

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import sounddevice
except Exception:
    _fake_sd = _types_mod.ModuleType("sounddevice")
    _fake_sd.InputStream = object
    _fake_sd.OutputStream = object
    _fake_sd.query_devices = lambda kind=None: []
    _fake_sd.default = SimpleNamespace(device=(0, 0))
    sys.modules["sounddevice"] = _fake_sd

try:
    from PySide6.QtWidgets import QApplication as _QA
    from PySide6.QtWidgets import QLabel as _QLabel
    from PySide6.QtWidgets import QVBoxLayout as _QVBoxLayout
    from PySide6.QtWidgets import QWidget as _QWidget
    _QT = True
except Exception:
    _QA = None
    _QT = False

_VA_SNAPSHOT = None
fr = None
wtrust = None
pages = None
SettingsAdvCardsMixin = None
BrainServicesMixin = None
OnboardingDialog = None
_APP = None


def setUpModule():
    global _VA_SNAPSHOT, fr, wtrust, pages, _APP
    global SettingsAdvCardsMixin, BrainServicesMixin
    global OnboardingDialog
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    from voice_assistant.core import feedback_report as _fr
    fr = _fr
    import gui.window_trust as _wt
    wtrust = _wt
    if not _QT:
        return
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    import gui.onboarding_pages as _pages
    pages = _pages
    from gui.onboarding import OnboardingDialog as _OD
    OnboardingDialog = _OD
    from gui.window_settings_advcards import SettingsAdvCardsMixin as _S
    SettingsAdvCardsMixin = _S
    from gui.window_brain_services import BrainServicesMixin as _B
    BrainServicesMixin = _B


def tearDownModule():
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        if key not in _VA_SNAPSHOT:
            del sys.modules[key]
    sys.modules.update(_VA_SNAPSHOT)


class _OptIn:
    def setUp(self):
        super().setUp()
        from voice_assistant.core.gui_facade import config as _cfg
        self._cfg = _cfg
        self._prior = bool(getattr(
            _cfg, "feedback_reporting_enabled", False))
        _cfg.feedback_reporting_enabled = True
        self.addCleanup(self._restore)

    def _restore(self):
        self._cfg.feedback_reporting_enabled = self._prior


class PendingLifecycleTests(_OptIn, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "pending.jsonl"

    def _file_bug(self):
        report = fr.build_bug_report(
            "did the wrong thing", "it opened the wrong file")
        self.assertTrue(fr.record_pending_report(
            report, path=self.path))
        return report

    def test_preview_is_the_exact_send_text(self):
        report = self._file_bug()
        preview = fr.report_preview_text(report)
        self.assertIn("VYUK problem report", preview)
        self.assertIn("Category: did the wrong thing", preview)
        self.assertIn("it opened the wrong file", preview)
        self.assertNotIn("approved", preview)

    def test_unapproved_report_cannot_be_sent_or_exported(self):
        report = self._file_bug()
        self.assertIsNone(fr.feedback_mailto(report))
        out = pathlib.Path(self._tmp.name) / "out.txt"
        self.assertIsNone(fr.export_report(report, out))
        self.assertFalse(out.exists())

    def test_approve_persists_and_preview_does_not_change(self):
        report = self._file_bug()
        before = fr.report_preview_text(report)
        approved = fr.approve_pending_report(0, path=self.path)
        self.assertIsNotNone(approved)
        self.assertTrue(fr.report_is_approved(approved))
        stored = fr.pending_reports(path=self.path)
        self.assertEqual(len(stored), 1)
        self.assertTrue(stored[0]["approved"])
        self.assertEqual(fr.report_preview_text(stored[0]), before)
        self.assertIn("approved, ready to send",
                      fr.pending_report_title(stored[0]))

    def test_mailto_carries_support_recipient_and_preview_body(self):
        self._file_bug()
        approved = fr.approve_pending_report(0, path=self.path)
        draft = fr.feedback_mailto(approved)
        self.assertIsNotNone(draft)
        self.assertEqual(draft["recipient"], "vyuk.support@gmail.com")
        self.assertEqual(draft["recipient"], fr.SUPPORT_EMAIL)
        self.assertEqual(draft["body"],
                         fr.report_preview_text(approved))
        self.assertTrue(draft["mailto"].startswith(
            "mailto:vyuk.support@gmail.com?subject="))
        self.assertIn(fr.report_preview_text(approved),
                      unquote(draft["mailto"]))

    def test_export_writes_exactly_the_preview(self):
        self._file_bug()
        approved = fr.approve_pending_report(0, path=self.path)
        out = pathlib.Path(self._tmp.name) / "report.txt"
        written = fr.export_report(approved, out)
        self.assertEqual(written, out)
        self.assertEqual(out.read_text(encoding="utf-8"),
                         fr.report_preview_text(approved))

    def test_delete_removes_the_report(self):
        self._file_bug()
        self.assertTrue(fr.delete_pending_report(0, path=self.path))
        self.assertEqual(fr.pending_reports(path=self.path), [])
        self.assertFalse(fr.delete_pending_report(0, path=self.path))

    def test_answer_feedback_preview_has_hash_not_words(self):
        report = fr.build_feedback_report(
            "wrong", "the secret answer text")
        self.assertTrue(fr.record_pending_report(
            report, path=self.path))
        preview = fr.report_preview_text(report)
        self.assertIn("Label: wrong", preview)
        self.assertIn(report["turn_hash"], preview)
        self.assertNotIn("the secret answer text", preview)
        approved = fr.approve_pending_report(0, path=self.path)
        self.assertEqual(approved, report)
        self.assertIsNone(fr.feedback_mailto(approved))
        draft = fr.feedback_mailto(approved, approved=True)
        self.assertEqual(draft["recipient"], fr.SUPPORT_EMAIL)

    def test_approve_out_of_range_is_none(self):
        self.assertIsNone(fr.approve_pending_report(0, path=self.path))
        self._file_bug()
        self.assertIsNone(fr.approve_pending_report(5, path=self.path))

    def test_opt_in_off_error_names_the_real_toggle_and_card(self):
        self._cfg.feedback_reporting_enabled = False
        with self.assertRaises(RuntimeError) as caught:
            fr.build_bug_report("crashed", "it crashed")
        message = str(caught.exception)
        self.assertIn(fr.FEEDBACK_TOGGLE_LABEL, message)
        self.assertIn("Privacy and permissions", message)
        self.assertIn("Feedback and crash reports card", message)
        self.assertNotIn("Send feedback", message)
        message.encode("ascii")

    def test_toggle_label_says_recording_not_sending(self):
        self.assertEqual(
            fr.FEEDBACK_TOGGLE_LABEL,
            "Record feedback and crash reports on this PC")


class TrustMailtoTests(unittest.TestCase):
    def test_bundle_mailto_prefills_support_recipient(self):
        prepared = wtrust.prepare_report_export(
            wtrust.build_report_bundle())
        draft = wtrust.mailto_draft(prepared)
        self.assertEqual(draft["recipient"], "vyuk.support@gmail.com")
        self.assertTrue(draft["mailto"].startswith(
            "mailto:vyuk.support@gmail.com?subject="))
        self.assertIn("attach", draft["body"])
        self.assertIn(draft["body"], unquote(draft["mailto"]))

    def test_bundle_mailto_respects_an_explicit_recipient(self):
        prepared = wtrust.prepare_report_export(
            wtrust.build_report_bundle())
        draft = wtrust.mailto_draft(
            prepared, recipient="someone@example.com")
        self.assertEqual(draft["recipient"], "someone@example.com")
        self.assertTrue(draft["mailto"].startswith(
            "mailto:someone@example.com?"))


@unittest.skipUnless(_QT, "Qt unavailable")
class FeedbackCardTests(_OptIn, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = pathlib.Path(self._tmp.name)
        from voice_assistant.core import config as _cfg_mod
        patcher = mock.patch.object(
            _cfg_mod, "DATA_DIR", self.data_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        report = fr.build_bug_report(
            "did nothing", "nothing happened when I asked")
        self.assertTrue(fr.record_pending_report(report))

        class _Harness(SettingsAdvCardsMixin, BrainServicesMixin):
            pass

        self.harness = _Harness()
        self.card_subtitles = {}

        def _record_card(_layout, _title, _subtitle=None):
            self.card_subtitles[_title] = _subtitle or ""
            return _QVBoxLayout()

        self.harness._settings_card = _record_card
        self.harness._brain_engine = lambda: "Gemini"
        self.harness.signals = None
        for _name in (
                "_open_activity_feed", "_open_cost_ledger",
                "_open_data_folder", "_open_egress_ledger",
                "_open_memory_panel", "_open_report_problem",
                "_open_templates", "_open_today",
                "_open_trust_status", "_open_unified_activity",
                "_show_page", "_show_recent_activity",
                "_w10_export_data", "_w10_import_data",
                "_w10_refresh_models", "_w10_remove_model",
                "_persist_config_setting"):
            setattr(self.harness, _name, lambda *a, **k: None)
        self.harness._build_adv_cards2(
            _QVBoxLayout(), _QVBoxLayout(), _QVBoxLayout())
        self.addCleanup(self._delete_widgets)

    def _delete_widgets(self):
        for name in ("lst_feedback_pending", "_feedback_preview",
                     "chk_feedback_reporting"):
            widget = getattr(self.harness, name, None)
            if widget is not None:
                widget.deleteLater()

    def test_toggle_label_and_subtitle_are_honest(self):
        chk = self.harness.chk_feedback_reporting
        self.assertEqual(
            chk.text(),
            "Record feedback and crash reports on this PC")
        copy = self.card_subtitles["Feedback & crash reports"]
        self.assertIn("Recorded on this PC only", copy)
        self.assertIn("Nothing leaves this PC", copy)
        self.assertIn("vyuk.support@gmail.com", copy)
        self.assertNotIn("Sends only", copy)

    def test_pending_list_preview_approve_export_delete(self):
        h = self.harness
        self.assertEqual(h.lst_feedback_pending.count(), 1)
        self.assertIn("waiting",
                      h.lst_feedback_pending.item(0).text())
        stored = fr.pending_reports()
        self.assertEqual(
            h._feedback_preview.toPlainText(),
            fr.report_preview_text(stored[0]))
        self.assertTrue(h.btn_feedback_approve.isEnabled())
        self.assertFalse(h.btn_feedback_email.isEnabled())
        self.assertFalse(h.btn_feedback_export.isEnabled())
        self.assertTrue(h.btn_feedback_delete.isEnabled())
        h.btn_feedback_approve.click()
        stored = fr.pending_reports()
        self.assertTrue(stored[0]["approved"])
        self.assertFalse(h.btn_feedback_approve.isEnabled())
        self.assertTrue(h.btn_feedback_email.isEnabled())
        self.assertTrue(h.btn_feedback_export.isEnabled())
        self.assertIn("Nothing has been sent yet",
                      h._feedback_action_status.text())
        out = self.data_dir / "exported.txt"
        with mock.patch(
                "gui.design_system.dialogs.HudDialog.pick_file",
                return_value=str(out)):
            h.btn_feedback_export.click()
        self.assertEqual(
            out.read_text(encoding="utf-8"),
            fr.report_preview_text(stored[0]))
        h.btn_feedback_delete.click()
        self.assertEqual(fr.pending_reports(), [])
        self.assertEqual(h.lst_feedback_pending.count(), 0)
        self.assertFalse(h.btn_feedback_email.isEnabled())

    def test_email_draft_opens_addressed_with_preview_body(self):
        h = self.harness
        h.btn_feedback_approve.click()
        stored = fr.pending_reports()
        opened = []
        with mock.patch(
                "PySide6.QtGui.QDesktopServices.openUrl",
                side_effect=lambda url: opened.append(
                    url.toString()) or True):
            h.btn_feedback_email.click()
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].startswith(
            "mailto:vyuk.support@gmail.com?"))
        self.assertIn(fr.report_preview_text(stored[0]),
                      unquote(opened[0]))
        self.assertIn("press send",
                      h._feedback_action_status.text())


@unittest.skipUnless(_QT, "Qt unavailable")
class ReleaseGateTests(unittest.TestCase):
    def test_shipped_state_is_testing(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VYUK_GOOGLE_RELEASE_STATE", None)
            self.assertEqual(pages.google_release_state(), "testing")
            self.assertEqual(pages.GOOGLE_RELEASE_STATE, "testing")

    def test_testing_gate_copy(self):
        gate = pages.google_signin_gate("testing")
        self.assertTrue(gate["available"])
        self.assertTrue(gate["testing"])
        self.assertIn("approved test users only", gate["beta_notice"])
        self.assertIn("vyuk.support@gmail.com", gate["beta_notice"])
        self.assertIn("added as a test user", gate["beta_notice"])
        self.assertIn("every 7 days", gate["expiry_line"])
        self.assertIn("once a week", gate["expiry_line"])
        gate["beta_notice"].encode("ascii")
        gate["expiry_line"].encode("ascii")

    def test_published_gate_drops_notices(self):
        gate = pages.google_signin_gate("published")
        self.assertTrue(gate["available"])
        self.assertFalse(gate["testing"])
        self.assertEqual(gate["beta_notice"], "")
        self.assertEqual(gate["expiry_line"], "")

    def test_closed_gate_offers_no_consent(self):
        gate = pages.google_signin_gate("closed")
        self.assertFalse(gate["available"])

    def test_unknown_state_reads_as_shipped(self):
        gate = pages.google_signin_gate("banana")
        self.assertEqual(gate["state"], "testing")
        with mock.patch.dict(
                os.environ,
                {"VYUK_GOOGLE_RELEASE_STATE": "banana"}):
            self.assertEqual(pages.google_release_state(), "testing")
        with mock.patch.dict(
                os.environ,
                {"VYUK_GOOGLE_RELEASE_STATE": "published"}):
            self.assertEqual(pages.google_release_state(),
                             "published")

    def test_support_email_matches_core(self):
        self.assertEqual(pages.GOOGLE_SUPPORT_EMAIL, fr.SUPPORT_EMAIL)


@unittest.skipUnless(_QT, "Qt unavailable")
class SigninPageGateTests(unittest.TestCase):
    def _host(self, state):
        gate = pages.google_signin_gate(state)

        class _Host(pages.PagesMixin):
            def __init__(self):
                self.brain_choice = "both"
                self.choice_cards = {}
                self._card_markers = {}
                self.ob_voice_buttons = []
                self._google_release_state = state
                self._google_signin_available = gate["available"]

            def _title_block(self, title, body):
                box = _QWidget()
                lay = _QVBoxLayout(box)
                lay.setContentsMargins(0, 0, 0, 0)
                t = _QLabel(title)
                t.setObjectName("pageTitle")
                b = _QLabel(body)
                b.setObjectName("muted")
                b.setWordWrap(True)
                lay.addWidget(t)
                lay.addWidget(b)
                return box

        return _Host()

    def _page(self, state, signed_in=False):
        host = self._host(state)
        from voice_assistant.core.gui_facade import (
            gemini_oauth as _oauth)
        from voice_assistant.core.gui_facade import (
            google_signin as _signin)
        with mock.patch.object(
                _oauth, "is_signed_in", return_value=signed_in), \
            mock.patch.object(
                _oauth, "signed_in_email",
                return_value="tester@example.com"), \
            mock.patch.object(
                _signin, "client_available", return_value=True):
            page = host._page_signin()
        self.addCleanup(page.deleteLater)
        return host, page

    def test_testing_page_names_test_users_and_expiry(self):
        host, _page = self._page("testing")
        self.assertFalse(host.ob_signin_beta_notice.isHidden())
        self.assertIn("approved test users only",
                      host.ob_signin_beta_notice.text())
        self.assertIn("vyuk.support@gmail.com",
                      host.ob_signin_beta_notice.text())
        self.assertFalse(host.ob_signin_expiry_line.isHidden())
        self.assertIn("every 7 days",
                      host.ob_signin_expiry_line.text())
        self.assertEqual(host.ob_btn_signin.text(),
                         "Continue with Google")
        self.assertTrue(host.ob_btn_signin.isEnabled())

    def test_testing_signed_in_keeps_expiry_line(self):
        host, _page = self._page("testing", signed_in=True)
        self.assertTrue(host.ob_signin_beta_notice.isHidden())
        self.assertFalse(host.ob_signin_expiry_line.isHidden())
        self.assertIn("every 7 days",
                      host.ob_signin_expiry_line.text())

    def test_published_page_has_no_testing_notices(self):
        host, _page = self._page("published")
        self.assertTrue(host.ob_signin_beta_notice.isHidden())
        self.assertTrue(host.ob_signin_expiry_line.isHidden())
        self.assertEqual(host.ob_btn_signin.text(),
                         "Continue with Google")

    def test_closed_page_shows_coming_soon_with_support(self):
        host, _page = self._page("closed")
        self.assertEqual(host.ob_btn_signin.text(),
                         "Google sign-in — coming soon")
        self.assertFalse(host.ob_btn_signin.isEnabled())
        self.assertIn("vyuk.support@gmail.com",
                      host.ob_signin_status.text())
        self.assertTrue(host.ob_btn_signin_skip.isEnabled())
        host._signin_google()
        self.assertFalse(getattr(host, "_ob_signin_running", False))


@unittest.skipUnless(_QT, "Qt unavailable")
class DialogGateTests(unittest.TestCase):
    def _dialog(self, state):
        with mock.patch.dict(
                os.environ,
                {"VYUK_GOOGLE_RELEASE_STATE": state}), \
            mock.patch(
                "voice_assistant.core.gui_facade.save_env_setting"):
            dlg = OnboardingDialog()
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_dialog_flag_comes_from_release_state(self):
        dlg = self._dialog("testing")
        self.assertEqual(dlg._google_release_state, "testing")
        self.assertTrue(dlg._google_signin_available)
        self.assertTrue(dlg._google_signin_is_available())
        dlg = self._dialog("published")
        self.assertEqual(dlg._google_release_state, "published")
        self.assertTrue(dlg._google_signin_available)
        dlg = self._dialog("closed")
        self.assertEqual(dlg._google_release_state, "closed")
        self.assertFalse(dlg._google_signin_available)
        self.assertFalse(dlg._google_signin_is_available())


if __name__ == "__main__":
    unittest.main()
