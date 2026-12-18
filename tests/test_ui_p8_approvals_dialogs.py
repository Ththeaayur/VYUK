"""P8 — Approvals, dialogs, and native-dialog replacement
(UI master plan §4.5/§4.6, §5.6, §7 A13/A14, §8 P8).

Offscreen Qt tests for the P8 deliverables:
- HudDialog.attach_countdown(): a visible countdown label +
  draining bar with the consequence of expiry, on every timed
  dialog; expiry runs the callback (Missed record + reject).
- Risk-scaled timeouts: low-risk asks get 180s, everything
  else the gate's 60s; high-risk never gets a shorter silent
  window — it gets a second confirmation on Allow.
- The Missed list: an expired approval/question/reconcile/
  recovery/plan is recorded and stays findable (Ask again /
  Deny still usable), never silently denied-and-forgotten.
- The timeout contract is preserved, not merged: approvals
  time out to denial; question/reconcile/recovery/plan time
  out to paused/"timeout" and the task stays paused.
- HudDialog.prompt_confirm(): one in-theme secure input with
  a confirm field (passphrase/PIN), mismatch error in place.
- HudDialog.pick_color(): in-theme colour picker — named
  theme-accent swatches + custom hex, no native QColorDialog.
- Source pins: no QInputDialog.getText( / QMessageBox /
  QColorDialog call sites in the P8 files.
"""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

for _key, _path in (
    ("voice_assistant", str(ROOT)),
    ("voice_assistant.core", str(ROOT / "core")),
    ("voice_assistant.gui", str(ROOT / "gui")),
):
    if _key not in sys.modules:
        _pkg = types.ModuleType(_key)
        _pkg.__path__ = [_path]
        sys.modules[_key] = _pkg

from PySide6.QtWidgets import QApplication, QPushButton, QWidget  # noqa: E402
from PySide6.QtCore import QTimer  # noqa: E402

from voice_assistant.gui import pending_approval as pa  # noqa: E402
from voice_assistant.gui import pending_question as pq  # noqa: E402
from voice_assistant.gui import pending_reconcile as pr  # noqa: E402
from voice_assistant.gui import pending_recovery as pv  # noqa: E402
from voice_assistant.gui import plan_approval_dialog as pad  # noqa: E402
from voice_assistant.gui.design_system.dialogs import HudDialog  # noqa: E402

P8_FILES = (
    "gui/pending_approval.py",
    "gui/pending_question.py",
    "gui/pending_reconcile.py",
    "gui/pending_recovery.py",
    "gui/plan_approval_dialog.py",
    "gui/always_allow_dialog.py",
    "gui/window_settings_advcards.py",
    "gui/design_system/dialogs.py",
)


def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


# ---------------------------------------------------------------- pure
class TestRiskScaledTimeouts(unittest.TestCase):
    def test_high_risk_tools(self):
        for tool in ("delete_file", "send_email", "purchase_item",
                     "transfer_money", "publish_post"):
            self.assertEqual(
                "high", pa.approval_risk({"tool": tool}),
                tool)

    def test_low_risk_tools(self):
        for tool in ("read_file", "list_files", "search_web",
                     "view_calendar"):
            self.assertEqual(
                "low", pa.approval_risk({"tool": tool}),
                tool)

    def test_medium_for_everything_else(self):
        self.assertEqual(
            "medium",
            pa.approval_risk({"tool": "menu_action",
                              "label": "Close tab",
                              "sentence": "close tab needs approval"}))

    def test_low_risk_gets_longer_timeout(self):
        self.assertEqual(180.0, pa.approval_timeout_s(
            {"tool": "read_file"}))

    def test_medium_and_high_keep_the_60s_default(self):
        self.assertEqual(60.0, pa.approval_timeout_s(
            {"tool": "menu_action", "label": "Close tab"}))
        self.assertEqual(60.0, pa.approval_timeout_s(
            {"tool": "delete_file"}))

    def test_consequence_names_the_missed_list(self):
        text = pa.approval_timeout_consequence(
            {"tool": "menu_action"}, 60.0)
        self.assertIn("60s", text)
        self.assertIn("Missed approvals", text)
        self.assertIn("denied", text)


class TestMissedStore(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_record_list_count_clear(self):
        entry = pa.record_missed_approval(
            "t1", {"tool": "menu_action", "label": "Close tab",
                   "sentence": "close tab needs approval"},
            kind="approval", outcome="timeout", timeout_s=60.0,
            data_dir=self.dir)
        self.assertEqual("t1", entry["task_id"])
        self.assertEqual("approval", entry["kind"])
        self.assertEqual("timeout", entry["outcome"])
        self.assertEqual(1, pa.missed_approvals_count(
            data_dir=self.dir))
        self.assertEqual("t1", pa.list_missed_approvals(
            data_dir=self.dir)[0]["task_id"])
        self.assertTrue(pa.clear_missed_approval(
            "t1", data_dir=self.dir))
        self.assertEqual(0, pa.missed_approvals_count(
            data_dir=self.dir))

    def test_re_timeout_replaces_the_same_task(self):
        for _ in range(2):
            pa.record_missed_approval(
                "t1", {"tool": "menu_action", "label": "Close tab"},
                data_dir=self.dir)
        self.assertEqual(1, pa.missed_approvals_count(
            data_dir=self.dir))

    def test_clear_all(self):
        pa.record_missed_approval("t1", {"tool": "a"},
                                  data_dir=self.dir)
        pa.record_missed_approval("t2", {"tool": "b"},
                                  data_dir=self.dir)
        pa.clear_all_missed_approvals(data_dir=self.dir)
        self.assertEqual(0, pa.missed_approvals_count(
            data_dir=self.dir))

    def test_broken_store_reads_empty(self):
        broken = Path(self.dir) / "missed_approvals.json"
        broken.write_text("{not json", encoding="utf-8")
        self.assertEqual([], pa.list_missed_approvals(
            data_dir=self.dir))
        self.assertEqual(0, pa.missed_approvals_count(
            data_dir=self.dir))


class TestNoNativeDialogsInP8Files(unittest.TestCase):
    def test_no_stock_input_or_message_or_colour_dialogs(self):
        # Call forms, not mentions: docstrings legitimately
        # name the stock dialogs they replace.
        for rel in P8_FILES:
            source = _read(rel)
            self.assertNotIn("QInputDialog.getText(", source, rel)
            self.assertNotIn("QMessageBox(", source, rel)
            self.assertNotIn("QColorDialog(", source, rel)
            self.assertNotIn("QColorDialog.getColor(", source, rel)

    def test_hud_dialog_has_the_p8_methods(self):
        for name in ("attach_countdown", "prompt_confirm",
                     "pick_color", "pick_file", "prompt"):
            self.assertTrue(callable(getattr(HudDialog, name, None)),
                            name)


# ---------------------------------------------------------------- Qt
class _QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls._tmp = tempfile.TemporaryDirectory()
        cls._orig_path = pa._missed_store_path
        tmp_path = Path(cls._tmp.name) / "missed_approvals.json"
        pa._missed_store_path = (
            lambda data_dir=None: tmp_path)
        cls._missed_path = tmp_path

    @classmethod
    def tearDownClass(cls):
        pa._missed_store_path = cls._orig_path
        cls._tmp.cleanup()

    def setUp(self):
        if self._missed_path.exists():
            self._missed_path.unlink()

    def _click_button(self, dialog, text):
        for btn in dialog.findChildren(QPushButton):
            if btn.text() == text or \
                    btn.accessibleName() == f"{text} accent":
                btn.click()
                return True
        return False

    def _click_top_dialog_button(self, text):
        for widget in QApplication.topLevelWidgets():
            if isinstance(widget, HudDialog) and widget.isVisible():
                if self._click_button(widget, text):
                    return True
        return False


class TestCountdown(_QtCase):
    def test_label_and_bar_show_the_consequence(self):
        dlg = HudDialog(None, title="t")
        dlg.attach_countdown(60, "If you don't answer, nothing happens.")
        self.assertEqual("60s left — If you don't answer, nothing happens.",
                         dlg._countdown_label.text())
        self.assertEqual(60, dlg._countdown_remaining_s)
        self.assertIsNotNone(dlg._countdown_bar)
        dlg.close()

    def test_expiry_runs_the_callback(self):
        from PySide6.QtTest import QTest

        fired = []
        dlg = HudDialog(None, title="t")
        dlg.attach_countdown(0.5, "expiry.", on_expire=lambda: fired.append(True))
        QTest.qWait(1200)
        self.assertEqual([True], fired)
        dlg.close()

    def test_countdown_ticks_down(self):
        from PySide6.QtTest import QTest

        dlg = HudDialog(None, title="t")
        dlg.attach_countdown(60, "ticking.")
        QTest.qWait(1300)
        self.assertLessEqual(dlg._countdown_remaining_s, 59)
        dlg.stop_countdown()
        dlg.close()


class TestPromptConfirm(_QtCase):
    def test_mismatch_stays_open_then_match_accepts(self):
        result = {}

        def _drive():
            dlg = next(
                (w for w in QApplication.topLevelWidgets()
                 if isinstance(w, HudDialog) and w.isVisible()), None)
            if dlg is None:
                return
            # Identity guard: a re-armed drive must never act
            # on a later test's dialog.
            if result.get("dlg") is not None \
                    and result["dlg"] is not dlg:
                return
            result["dlg"] = dlg
            first = getattr(dlg, "_prompt_confirm_first", None)
            second = getattr(dlg, "_prompt_confirm_second", None)
            if first is None or second is None:
                return
            if result.get("phase") is None:
                first.setText("secret-1")
                second.setText("secret-2")
                result["phase"] = "mismatch"
                self._click_button(dlg, "Set passphrase")
                QTimer.singleShot(100, _drive)
            elif result["phase"] == "mismatch":
                # The mismatch error shows in place and the
                # dialog is still open.
                error = getattr(dlg, "_prompt_confirm_error", None)
                result["error_visible"] = bool(
                    error is not None and error.isVisible())
                second.setText("secret-1")
                result["phase"] = "match"
                self._click_button(dlg, "Set passphrase")

        QTimer.singleShot(0, _drive)
        value = HudDialog.prompt_confirm(
            None, "Set backup passphrase",
            "Backups will be encrypted with this passphrase.",
            "Type the passphrase again to confirm.",
            placeholder="Backup passphrase",
            masked=True, ok_label="Set passphrase")
        self.assertEqual("secret-1", value)
        self.assertTrue(result.get("error_visible"))

    def test_cancel_returns_none(self):
        QTimer.singleShot(
            0, lambda: self._click_top_dialog_button("Cancel"))
        value = HudDialog.prompt_confirm(
            None, "Set backup passphrase", "Body.",
            "Type it again.", masked=True, ok_label="Set passphrase")
        self.assertIsNone(value)

    def test_show_toggle_unmasks_both_fields(self):
        from PySide6.QtWidgets import QCheckBox, QLineEdit

        seen = {}

        def _drive():
            dlg = next(
                (w for w in QApplication.topLevelWidgets()
                 if isinstance(w, HudDialog) and w.isVisible()), None)
            if dlg is None:
                return
            first = getattr(dlg, "_prompt_confirm_first", None)
            second = getattr(dlg, "_prompt_confirm_second", None)
            for box in dlg.findChildren(QCheckBox):
                if box.text() == "Show":
                    box.setChecked(True)
            if first is not None and second is not None:
                seen["modes"] = (first.echoMode(), second.echoMode())
            QTimer.singleShot(
                100, lambda: self._click_top_dialog_button("Cancel"))

        QTimer.singleShot(0, _drive)
        HudDialog.prompt_confirm(
            None, "Set backup passphrase", "Body.",
            "Type it again.", masked=True, ok_label="Set passphrase")
        self.assertEqual(
            (QLineEdit.EchoMode.Normal, QLineEdit.EchoMode.Normal),
            seen.get("modes"))


class TestPickColor(_QtCase):
    def test_swatch_pick_returns_the_named_accent(self):
        QTimer.singleShot(
            0, lambda: self._click_top_dialog_button("Violet"))
        QTimer.singleShot(
            100, lambda: self._click_top_dialog_button("Use this colour"))
        value = HudDialog.pick_color(None, "Pick a colour")
        self.assertEqual("#A78BFA", value)

    def test_custom_hex_returns_upper_case(self):
        def _drive():
            dlg = next(
                (w for w in QApplication.topLevelWidgets()
                 if isinstance(w, HudDialog) and w.isVisible()), None)
            if dlg is None:
                return
            field = getattr(dlg, "_pick_color_hex_field", None)
            if field is not None:
                field.setText("#ff8800")
            QTimer.singleShot(
                100, lambda: self._click_top_dialog_button("Use this colour"))

        QTimer.singleShot(0, _drive)
        value = HudDialog.pick_color(None, "Pick a colour")
        self.assertEqual("#FF8800", value)

    def test_invalid_hex_stays_open_with_error_in_place(self):
        seen = {}

        def _drive():
            dlg = next(
                (w for w in QApplication.topLevelWidgets()
                 if isinstance(w, HudDialog) and w.isVisible()), None)
            if dlg is None:
                return
            # Identity guard: a re-armed drive must never act
            # on a later test's dialog.
            if seen.get("dlg") is not None and seen["dlg"] is not dlg:
                return
            seen["dlg"] = dlg
            if seen.get("phase") is None:
                field = getattr(dlg, "_pick_color_hex_field", None)
                if field is not None:
                    field.setText("not-a-colour")
                seen["phase"] = "bad"
                self._click_button(dlg, "Use this colour")
                QTimer.singleShot(100, _drive)
            elif seen.get("phase") == "bad":
                error = getattr(dlg, "_pick_color_error", None)
                seen["error_visible"] = bool(
                    error is not None and error.isVisible())
                seen["still_open"] = dlg.isVisible()
                self._click_button(dlg, "Cancel")

        QTimer.singleShot(0, _drive)
        value = HudDialog.pick_color(None, "Pick a colour")
        self.assertIsNone(value)
        self.assertTrue(seen.get("error_visible"))
        self.assertTrue(seen.get("still_open"))


class TestPresentApproval(_QtCase):
    def _stub_window(self):
        class Stub(QWidget):
            def _build_confirm_dialog(self, tool, summary, **_kw):
                dlg = HudDialog(self, title="confirm")
                dlg.add_title("Confirm?")
                dlg.add_body(summary)
                dlg.add_buttons([
                    ("allow", "Allow once", "accept", False, False),
                    ("deny", "Don't allow", "reject", True, False),
                ])
                return dlg

            def _build_plain_confirm_dialog(self, tool, summary,
                                            **_kw):
                return self._build_confirm_dialog(tool, summary)

        return Stub()

    def test_timeout_denies_and_records_missed(self):
        window = self._stub_window()
        pending = {"tool": "menu_action", "label": "Close tab",
                   "sentence": "close tab needs approval"}
        self.assertFalse(pa.present_pending_dialog(
            window, pending, timeout_s=0.5, task_id="t-timeout"))
        entries = pa.list_missed_approvals()
        self.assertEqual(1, len(entries))
        self.assertEqual("t-timeout", entries[0]["task_id"])
        self.assertEqual("approval", entries[0]["kind"])
        self.assertEqual("timeout", entries[0]["outcome"])

    def test_countdown_label_visible_while_dialog_is_open(self):
        window = self._stub_window()
        seen = {}

        def _record_and_deny():
            dlg = next(
                (w for w in QApplication.topLevelWidgets()
                 if isinstance(w, HudDialog) and w.isVisible()), None)
            if dlg is not None and dlg._countdown_label is not None:
                seen["label"] = dlg._countdown_label.text()
            self._click_top_dialog_button("Don't allow")

        QTimer.singleShot(0, _record_and_deny)
        pending = {"tool": "menu_action", "label": "Close tab"}
        self.assertFalse(pa.present_pending_dialog(
            window, pending, timeout_s=60, task_id="t-label"))
        self.assertIn("60s left", seen.get("label", ""))
        self.assertIn("Missed approvals", seen.get("label", ""))

    def test_low_risk_dialog_counts_down_from_180(self):
        window = self._stub_window()
        seen = {}

        def _record_and_deny():
            dlg = next(
                (w for w in QApplication.topLevelWidgets()
                 if isinstance(w, HudDialog) and w.isVisible()), None)
            if dlg is not None:
                seen["remaining"] = dlg._countdown_remaining_s
            self._click_top_dialog_button("Don't allow")

        QTimer.singleShot(0, _record_and_deny)
        pending = {"tool": "read_file", "label": "Read notes"}
        self.assertFalse(pa.present_pending_dialog(
            window, pending, task_id="t-low"))
        self.assertEqual(180, seen.get("remaining"))

    def test_allow_returns_true_and_records_nothing(self):
        window = self._stub_window()
        QTimer.singleShot(
            0, lambda: self._click_top_dialog_button("Allow once"))
        pending = {"tool": "menu_action", "label": "Close tab"}
        self.assertTrue(pa.present_pending_dialog(
            window, pending, timeout_s=60, task_id="t-allow"))
        self.assertEqual([], pa.list_missed_approvals())

    def test_high_risk_allow_needs_a_second_yes(self):
        window = self._stub_window()
        QTimer.singleShot(
            0, lambda: self._click_top_dialog_button("Allow once"))
        QTimer.singleShot(
            200, lambda: self._click_top_dialog_button("Yes"))
        pending = {"tool": "send_email", "label": "Send email",
                   "sentence": "send this email"}
        self.assertTrue(pa.present_pending_dialog(
            window, pending, timeout_s=60, task_id="t-high-yes"))

    def test_high_risk_allow_denied_by_second_no(self):
        window = self._stub_window()
        QTimer.singleShot(
            0, lambda: self._click_top_dialog_button("Allow once"))
        QTimer.singleShot(
            200, lambda: self._click_top_dialog_button("No"))
        pending = {"tool": "delete_file", "label": "Delete file"}
        self.assertFalse(pa.present_pending_dialog(
            window, pending, timeout_s=60, task_id="t-high-no"))


class TestPresentOthersPreserveTimeoutContract(_QtCase):
    def test_question_timeout_pauses_and_records_missed(self):
        pending = {"tool": "search", "label": "Pick a date",
                   "question": "Which date?",
                   "options": ["Today", "Tomorrow"]}
        result = pq.present_question_dialog(
            None, pending, timeout_s=0.5, task_id="t-q")
        self.assertEqual("timeout", result["outcome"])
        self.assertIsNone(result["answer"])
        entries = pa.list_missed_approvals()
        self.assertEqual(1, len(entries))
        self.assertEqual("question", entries[0]["kind"])

    def test_question_answer_still_works(self):
        pending = {"tool": "search", "label": "Pick a date",
                   "question": "Which date?",
                   "options": ["Today", "Tomorrow"]}
        QTimer.singleShot(
            0, lambda: self._click_top_dialog_button("Today"))
        result = pq.present_question_dialog(
            None, pending, timeout_s=60, task_id="t-q2")
        self.assertEqual("answered", result["outcome"])
        self.assertEqual("Today", result["answer"])
        self.assertEqual([], pa.list_missed_approvals())

    def test_reconcile_timeout_pauses_and_records_missed(self):
        pending = {"tool": "write_file", "label": "Save notes",
                   "question": "Did that step apply before the crash?",
                   "reason": "The file could not be re-read."}
        result = pr.present_reconcile_dialog(
            None, pending, timeout_s=0.5, task_id="t-r")
        self.assertEqual("timeout", result["outcome"])
        self.assertIsNone(result["applied"])
        entries = pa.list_missed_approvals()
        self.assertEqual(1, len(entries))
        self.assertEqual("reconcile", entries[0]["kind"])

    def test_recovery_timeout_decides_nothing_but_records(self):
        offer = {"kind": "task", "id": "t-rec",
                 "title": "Write notes",
                 "line": "Write notes · 1 of 3 step(s) done",
                 "summary": {"task_id": "t-rec", "state": "paused"}}
        result = pv.present_recovery_dialog(
            None, offer, timeout_s=0.5)
        self.assertEqual("timeout", result)
        entries = pa.list_missed_approvals()
        self.assertEqual(1, len(entries))
        self.assertEqual("recovery", entries[0]["kind"])

    def test_plan_timeout_approves_nothing_but_records(self):
        preview = {"approvable": [
            {"index": 0, "tool": "read_file", "label": "Read notes",
             "summary": "read notes"}],
            "still_individual": [], "no_ask": 0}
        indices, outcome = pad.present_plan_approval_dialog_ex(
            None, "Write notes", preview, timeout_s=0.5,
            task_id="t-plan")
        self.assertEqual([], indices)
        self.assertEqual("timeout", outcome)
        entries = pa.list_missed_approvals()
        self.assertEqual(1, len(entries))
        self.assertEqual("plan", entries[0]["kind"])


class TestMissedDialog(_QtCase):
    def test_empty_list_shows_the_empty_state(self):
        from PySide6.QtWidgets import QLabel

        dlg = pa.build_missed_approvals_dialog(None, entries=[])
        self.assertEqual([], dlg._missed_entries)
        self.assertIsNone(dlg._missed_outcome)
        texts = [label.text() for label in dlg.findChildren(QLabel)]
        self.assertTrue(any("Nothing missed" in t for t in texts))
        dlg.close()

    def test_ask_again_returns_reask(self):
        entries = [pa.record_missed_approval(
            "t1", {"tool": "menu_action", "label": "Close tab"},
            kind="approval", outcome="timeout", timeout_s=60.0)]
        QTimer.singleShot(
            0, lambda: self._click_top_dialog_button("Ask again"))
        outcome = pa.present_missed_approvals_dialog(None)
        self.assertEqual(("t1", "reask"), outcome)

    def test_deny_returns_deny(self):
        pa.record_missed_approval(
            "t1", {"tool": "menu_action", "label": "Close tab"},
            kind="approval", outcome="timeout", timeout_s=60.0)
        QTimer.singleShot(
            0, lambda: self._click_top_dialog_button("Deny"))
        outcome = pa.present_missed_approvals_dialog(None)
        self.assertEqual(("t1", "deny"), outcome)

    def test_close_returns_none(self):
        pa.record_missed_approval(
            "t1", {"tool": "menu_action", "label": "Close tab"},
            kind="approval", outcome="timeout", timeout_s=60.0)
        QTimer.singleShot(
            0, lambda: self._click_top_dialog_button("Close"))
        outcome = pa.present_missed_approvals_dialog(None)
        self.assertIsNone(outcome)


if __name__ == "__main__":
    unittest.main()
