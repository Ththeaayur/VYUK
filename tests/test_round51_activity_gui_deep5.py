import datetime
import os
import pathlib
import sys
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _name, _path in (
        ("voice_assistant", ROOT),
        ("voice_assistant.core", ROOT / "core"),
        ("voice_assistant.gui", ROOT / "gui")):
    if _name not in sys.modules:
        _pkg = types.ModuleType(_name)
        _pkg.__path__ = [str(_path)]
        sys.modules[_name] = _pkg

from gui import room_activity as ra
from gui import window_activity as wa
from gui.pending_question import interrupted_pending_questions
from gui.pending_reconcile import interrupted_pending_reconciles
from gui.task_state import mission_state_for_record, render_task


def _rec(task_id="1", state="running", title="Task", outcomes=(),
         steps=1, **extra):
    record = {
        "task_id": task_id, "state": state, "title": title,
        "updated_at": "2026-12-20T09:00:00",
        "steps": [{"tool": "send_email", "label": "Send",
                   "handle_id": f"h-{task_id}"}] * steps,
        "outcomes": list(outcomes),
    }
    record.update(extra)
    return record


class TestActivityDeep5Model(unittest.TestCase):
    def test_running_pending_question_visible_and_waiting(self):
        record = _rec(pending_question={"question": "Which file?"})
        rendered = render_task(record)
        self.assertEqual(rendered["state"], "Needs an answer")
        self.assertIn("Which file?", rendered["rationale"])
        self.assertIn("Pending question: Which file?",
                      rendered["details_text"])
        counts = ra.headline_counts([record])
        self.assertEqual(counts["waiting"], 1)
        self.assertIn("1 waiting on you",
                      ra.headline_line("in_progress", counts))
        decision = _rec(pending_reconcile={"question": "Did it apply?"})
        self.assertEqual(render_task(decision)["state"],
                         "Needs a decision")
        self.assertEqual(ra.headline_counts([decision])["waiting"], 1)

    def test_args_summary_secret_segments_and_nested(self):
        record = _rec(steps=1)
        record["steps"] = [{
            "tool": "send_email", "label": "send_email",
            "args": {"pin": "1234", "otp": "9999",
                     "private_key": "abc", "author": "bob",
                     "config": {"nested": True}, "items": [1]}}]
        rationale = render_task(record)["rationale"]
        self.assertNotIn("1234", rationale)
        self.assertNotIn("9999", rationale)
        self.assertNotIn('"abc"', rationale)
        self.assertIn('"author": "bob"', rationale)
        self.assertIn('"config": "(nested)"', rationale)

    def test_verification_verdict_variants_named(self):
        for verdict in ("not_met", "not met", "failed", "unmet"):
            rendered = render_task(_rec(
                state="completed", outcomes=[{"status": "success"}],
                verification=[{"label": "Step", "verdict": verdict}]))
            self.assertIn("Stored as complete", rendered["rationale"],
                          verdict)
            self.assertIn("verification not-met",
                          rendered["rationale"], verdict)

    def test_latest_finished_fallback_and_mission_live_count(self):
        counts = ra.headline_counts([
            _rec(state="completed", title="",
                 classification="Email sent")])
        self.assertEqual(counts["latest_finished"], "Email sent")
        mapped = mission_state_for_record(_rec(), live_count=0)
        self.assertEqual(mapped["live_count"], 1)

    def test_path_strip_variants(self):
        for raw in (r"C:/Users/a/secret.txt", "~/secret.txt",
                    "file:///home/a/secret.txt"):
            cleaned = ra.strip_absolute_paths(f"see {raw} now")
            self.assertIn("secret.txt", cleaned, raw)
            self.assertNotIn("Users", cleaned, raw)
            self.assertNotIn("/home", cleaned, raw)
            self.assertNotIn("~/", cleaned, raw)
        self.assertIn("https://x.com/a/b", ra.strip_absolute_paths(
            "see https://x.com/a/b"))

    def test_progress_frac_huge_and_leading_zeros(self):
        self.assertEqual(ra.progress_frac("9" * 5000 + "/2 steps"), "")
        self.assertEqual(ra.progress_frac("01/02 steps"), "1/2")

    def test_reminder_fired_shapes_and_overdue_today(self):
        today = datetime.date(2026, 12, 21)
        now = datetime.datetime(2026, 12, 21, 9, 0)
        reminders = [
            {"fire_at": "2026-12-21T08:00:00"},
            {"fire_at": "2026-12-21T10:00:00"},
            {"fire_at": "2026-12-21T11:00:00", "fired": "true"},
            {"fire_at": "2026-12-20T11:00:00", "fired": "false"},
        ]
        self.assertEqual(ra.due_today(reminders, today), (2, 3))
        line = ra.scheduled_line(reminders, today, now=now)
        self.assertIn("1 due today", line)
        self.assertIn("2 overdue", line)
        self.assertIn("next 10:00", line)
        self.assertIn("1 already spoken", line)

    def test_feed_when_hidden_chars_stripped(self):
        entry = wa._normalise_entry({
            "id": 1, "ts": "2026\u202e-12-21",
            "data": {"text": "Hi"}})
        self.assertNotIn("\u202e", entry["when"])

    def test_interrupted_queue_shapes(self):
        summaries = [
            {"task_id": 0, "pending_question": {"question": "Q?"}},
            {"task_id": "2", "pending_question": {"question": "  "}},
            {"task_id": "3", "pending_question": {"question": 123}},
            {"task_id": " ", "pending_question": {"question": "Q?"}},
        ]
        self.assertEqual(
            [task_id for task_id, _ in
             interrupted_pending_questions(summaries)], ["0"])
        summaries = [
            {"task_id": 0, "pending_reconcile": {"question": "D?"}},
            {"task_id": "2", "pending_reconcile": {"question": []}},
        ]
        self.assertEqual(
            [task_id for task_id, _ in
             interrupted_pending_reconciles(summaries)], ["0"])


try:
    from PySide6.QtWidgets import QApplication, QLabel, QListWidget, QPushButton, QTextEdit, QWidget
    from gui.window_memory_activity import (
        MemoryActivityMixin, _ApprovalCard, _clean_count,
        _pending_text, _queue_count)
    from gui.window_pages_activity import PagesActivityMixin
    _QT = True
except Exception:
    _QT = False


@unittest.skipUnless(_QT, "Qt unavailable")
class TestActivityDeep5Gui(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_queue_count_alignment(self):
        records = [
            _rec(0, " Paused ",
                 pending_question={"question": "Q?"}),
            _rec("2", "paused", kind=" Goal ",
                 pending_question={"question": "Q?"}),
            _rec("3", "paused",
                 pending_question={"question": "\u202e"}),
            _rec("4", "paused",
                 pending_question={"question": 123}),
            _rec(" ", "paused",
                 pending_question={"question": "Q?"}),
            _rec("5", "running",
                 pending_question={"question": "Q?"}),
        ]
        self.assertEqual(
            _queue_count(records, "pending_question", "question"), 2)
        self.assertEqual(_pending_text(
            _rec(pending_approval={"tool": "\u202e"}),
            "pending_approval", "tool"), "")
        self.assertEqual(_clean_count(10 ** 20), 9999)

    def test_approval_card_tool_hidden_stripped(self):
        window = QWidget()
        self.addCleanup(window.deleteLater)
        window._refresh_activity_tabs = lambda: None
        window._resolve_pending = lambda task_id, approved: None
        card = _ApprovalCard(window, "t1", {
            "tool": "send\u202e_email", "sentence": "Send it?"})
        self.addCleanup(card.deleteLater)
        texts = [lbl.text() for lbl in card.findChildren(QLabel)]
        self.assertFalse(any("\u202e" in text for text in texts), texts)
        self.assertTrue(any("send_email" in text for text in texts),
                        texts)


if __name__ == "__main__":
    unittest.main()
