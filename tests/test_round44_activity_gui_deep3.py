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
from gui.task_state import mission_state_for_record, render_task


def _rec(task_id="1", state="running", title="Task", outcomes=(),
         steps=2, **extra):
    record = {
        "task_id": task_id, "state": state, "title": title,
        "updated_at": "2026-12-18T09:00:00",
        "steps": [{"tool": "menu_action", "label": "Step",
                   "handle_id": f"h-{task_id}"}] * steps,
        "outcomes": list(outcomes),
    }
    record.update(extra)
    return record


SUCCESS = {"status": "success"}


class TestActivityModelDeep3(unittest.TestCase):
    def test_needs_answer_action_and_details(self):
        rendered = render_task(_rec(
            state="paused",
            pending_question={"question": "Which file?"},
            pending_reconcile={"question": "Did it apply?"}))
        self.assertEqual(rendered["state"], "Needs an answer")
        self.assertEqual(rendered["action"], "Waiting on your answer")
        self.assertIn("Which file?", rendered["rationale"])
        self.assertIn("Pending question: Which file?",
                      rendered["details_text"])
        self.assertIn("Pending decision: Did it apply?",
                      rendered["details_text"])
        verifying = render_task(_rec(
            state="verifying",
            pending_question={"question": "Which file?"}))
        self.assertEqual(verifying["state"], "Needs an answer")

    def test_in_progress_outcome_not_failed(self):
        for status in ("running", "pending", "started", ""):
            rendered = render_task(_rec(outcomes=[{"status": status}]))
            self.assertEqual(rendered["state"], "Running", status)
            self.assertIn("1 unfinished", rendered["details_text"])
        failed = render_task(_rec(outcomes=[{"status": "failure"}]))
        self.assertEqual(failed["state"], "Failed")

    def test_completed_inconsistency_named(self):
        rendered = render_task(_rec(
            state="completed",
            outcomes=[SUCCESS, {"status": "failure"}]))
        self.assertEqual(rendered["state"], "Done")
        self.assertIn("Stored as complete", rendered["rationale"])
        self.assertIn("1 failed", rendered["rationale"])
        not_met = render_task(_rec(
            state="completed", outcomes=[SUCCESS, SUCCESS],
            verification=[{"label": "Step", "verdict": "not-met"}]))
        self.assertIn("verification not-met", not_met["rationale"])
        extra = render_task(_rec(state="completed", steps=0,
                                 outcomes=[SUCCESS]))
        self.assertIn("Extra outcome records", extra["details_text"])
        self.assertIn("1 (not counted)", extra["details_text"])

    def test_hidden_chars_stripped(self):
        rendered = render_task(_rec(title="Safe\u202egnp.exe\u200b"))
        self.assertEqual(rendered["title"], "Safegnp.exe")
        self.assertNotIn("\u202e", ra.headline_line(
            "history", {"finished": 1,
                        "latest_finished": "a\u202eb"}))
        self.assertEqual(wa._clean_title("a\u202eb\x7fc"), "abc")
        self.assertEqual(ra.error_line("", None, ""),
                         "This failed — I don't know why this "
                         "failed. Try again.")
        self.assertIn("https://x.com/a/b", ra.strip_absolute_paths(
            "see https://x.com/a/b and /home/u/secret.txt"))
        self.assertNotIn("secret.txt", ra.strip_absolute_paths(
            "see https://x.com/a/b").replace("https://x.com/a/b", ""))

    def test_args_summary_shapes(self):
        def rationale(args):
            return render_task({
                "state": "running", "title": "T",
                "steps": [{"tool": "a", "label": "a", "args": args}],
                "outcomes": []})["rationale"]
        self.assertIn('"x": 1', rationale(
            {"_truncated": "false", "x": 1}))
        self.assertIn("truncated", rationale(
            {"_truncated": True, "x": 1}))
        self.assertNotIn("Infinity", rationale({"x": float("inf")}))
        self.assertNotIn("NaN", rationale({"x": float("nan")}))
        self.assertIn("(hidden)", rationale({"password": "hunter2"}))
        self.assertNotIn("hunter2", rationale({"password": "hunter2"}))
        both = rationale({"a b": 1, "a  b": 2})
        self.assertIn('"a b": 1', both)
        self.assertIn('"a b (2)": 2', both)

    def test_mission_mapper_pending_and_failed(self):
        question = mission_state_for_record(_rec(
            state="paused", pending_question={"question": "?"}))
        self.assertEqual(question["permission"], "required")
        self.assertIsNone(mission_state_for_record(
            _rec(outcomes=[{"status": "failure"}])))
        capped = mission_state_for_record(_rec(), live_count=10 ** 20)
        self.assertEqual(capped["live_count"], 999)

    def test_headline_and_badge_count_shapes(self):
        self.assertIn("9999", ra.headline_line(
            "in_progress", {"live": 10 ** 20, "waiting": 5}))
        from gui.sidebar_badges import badge_text
        self.assertEqual(badge_text(True), "")
        self.assertEqual(badge_text(1.9), "")
        self.assertEqual(badge_text("5"), "")
        self.assertEqual(badge_text(float("inf")), "")
        self.assertEqual(badge_text(5), "5")

    def test_feed_entry_and_undo_shapes(self):
        entry = wa._normalise_entry({
            "id": 0, "data": {"text": 0, "undoable": False},
            "can_undo": True})
        self.assertEqual(entry["action_id"], "0")
        self.assertEqual(entry["title"], "0")
        self.assertFalse(entry["undoable"])
        self.assertIn("unreadable", wa.render_feed_text(
            {"available": True, "entries": "abc"}))
        fake = mock.Mock()
        calls = []

        def executor(action_id):
            calls.append(action_id)
            raise TypeError("boom inside executor")

        fake.execute_undo.side_effect = executor
        with mock.patch.object(wa, "_record_family",
                               return_value=fake):
            result = wa.perform_undo("x")
            self.assertFalse(result["ok"])
            self.assertEqual(calls, ["x"])
            self.assertFalse(wa.perform_undo("a\nb")["ok"])
            self.assertEqual(calls, ["x"])


try:
    from PySide6.QtWidgets import (
        QApplication, QLabel, QListWidget, QPushButton, QTextEdit,
        QWidget)
    from gui.window_memory_activity import (
        MemoryActivityMixin, _ApprovalCard, _queue_count)
    from gui.window_pages_activity import PagesActivityMixin
    _QT = True
except Exception:
    _QT = False


@unittest.skipUnless(_QT, "Qt unavailable")
class TestActivityRefreshDeep3(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _fake(self, records):
        import voice_assistant.core.gui_facade as facade

        class Fake(QWidget, MemoryActivityMixin,
                   PagesActivityMixin):
            pass

        fake = Fake()
        fake._activity_in_progress_list = QListWidget(fake)
        fake._activity_history_list = QListWidget(fake)
        fake._mission_log_list = QListWidget(fake)
        fake._activity_journal_list = QListWidget(fake)
        fake._mission_log_detail = QTextEdit(fake)
        fake._mission_log_trace = mock.Mock()
        fake._activity_headlines = {
            name: {"line": QLabel("stale", fake)}
            for name in ("in_progress", "history", "mission_log",
                         "scheduled")}
        fake._history_state = "All"
        fake._history_days = 0
        fake._mission_log_state = "All"
        fake._mission_log_days = 0
        for state in ("All", "Done", "Failed", "Partial",
                      "Cancelled"):
            btn = QPushButton(state, fake)
            btn.setObjectName(f"historyFilter-{state}")
        fake._activity_pending_btn = QPushButton("pending", fake)
        fake._activity_question_btn = QPushButton("question", fake)
        fake._activity_reconcile_btn = QPushButton("reconcile", fake)
        fake._activity_missed_btn = QPushButton("missed", fake)
        fake._activity_journal_label = QLabel("Journal", fake)
        fake._activity_journal_footer = QLabel("footer", fake)
        fake._refresh_reminders = lambda: None
        fake._fit_activity_tabs_height = lambda: None
        fake._fit_activity_tabs_height_later = lambda: None
        fake._update_activity_recovery_offer = lambda records: None
        fake._update_activity_away_report_offer = lambda: None
        fake._mission_rail = mock.Mock()
        fake._mission_rail.findChildren.return_value = []
        ledger = mock.Mock()
        ledger.all_records.return_value = records
        patcher = mock.patch.object(
            facade, "TaskLedger", return_value=ledger)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(fake.deleteLater)
        return fake

    def test_load_failure_clears_stale_counts(self):
        fake = self._fake({"not": "a list"})
        fake._activity_journal_list.addItem("stale journal row")
        fake._refresh_activity_tabs()
        for name in ("in_progress", "history", "mission_log"):
            self.assertEqual(
                fake._activity_headlines[name]["line"].text(),
                "Task history unavailable")
        self.assertTrue(fake._activity_pending_btn.isHidden())
        self.assertTrue(fake._activity_question_btn.isHidden())
        self.assertEqual(fake._activity_journal_list.count(), 0)
        self.assertEqual(fake._activity_journal_label.text(),
                         "Journal — unavailable")
        fake._mission_rail.set_mission_state.assert_called_with(None)

    def test_queue_count_mirrors_queue(self):
        records = [
            _rec("1", "verifying",
                 pending_question={"question": "?"}),
            _rec("2", "paused", kind="goal",
                 pending_question={"question": "?"}),
            _rec("", "paused",
                 pending_question={"question": "?"}),
            _rec("3", "completed",
                 pending_question={"question": "?"}),
            _rec("4", "running",
                 pending_question={"question": "?"}),
        ]
        self.assertEqual(
            _queue_count(records, "pending_question", "question"), 2)

    def test_rail_shows_newest_mappable(self):
        fake = self._fake([])
        fake._publish_mission_rail([
            _rec("new", "pending", "Queued job"),
            _rec("old", "running", "Running job"),
            _rec("older", "paused", "Paused job"),
        ])
        mapped = fake._mission_rail.set_mission_state.call_args.args[0]
        self.assertEqual(mapped["goal"], "Running job")
        self.assertEqual(mapped["live_count"], 2)
        self.assertEqual(fake._mission_rail_task_id, "old")

    def test_approval_card_resolve_failure_keeps_card(self):
        window = QWidget()
        self.addCleanup(window.deleteLater)
        window._refresh_activity_tabs = lambda: None
        seen = []

        def resolver(task_id, approved):
            seen.append(approved)
            raise RuntimeError("ledger locked")

        window._resolve_pending = resolver
        card = _ApprovalCard(window, "t1", {"tool": "send_email"})
        self.addCleanup(card.deleteLater)
        card._resolve("false")
        self.assertEqual(seen, [False])
        self.assertFalse(card._resolved)
        self.assertIn("did not land", card._countdown.text())
        card._expire()
        self.assertFalse(card._resolved)
        self.assertIn("denial did not land", card._countdown.text())
        self.assertFalse(card._allow_btn.isEnabled())
        self.assertTrue(card._deny_btn.isEnabled())

    def test_approval_card_summary_capped(self):
        window = QWidget()
        self.addCleanup(window.deleteLater)
        window._refresh_activity_tabs = lambda: None
        window._resolve_pending = lambda task_id, approved: None
        pending = {"tool": "x", "sentence": "\n".join(
            f"line {i}" for i in range(30))}
        card = _ApprovalCard(window, "t1", pending)
        self.addCleanup(card.deleteLater)
        texts = [lbl.text() for lbl in card.findChildren(QLabel)]
        self.assertTrue(any("more line(s) not shown" in t
                            for t in texts), texts)
        card.set_remaining("false")
        self.assertEqual(card._remaining, 60)

    def test_badge_accent_injection_refused(self):
        from gui.sidebar_badges import make_badge, set_badge
        button = QPushButton("Activity")
        self.addCleanup(button.deleteLater)
        badge = make_badge(button, accent="red; } QLabel { color: red")
        set_badge(badge, button, 3, "false",
                  accent="red; } QLabel { color: red")
        self.assertNotIn("QLabel { color: red }",
                         badge.styleSheet().replace(
                             "QLabel#navBadge", ""))
        self.assertEqual(badge.text(), "3")


if __name__ == "__main__":
    unittest.main()
