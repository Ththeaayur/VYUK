import datetime
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import types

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


def _rec(task_id, state, title="Task", updated="2026-12-18T09:00:00",
         outcomes=(), steps=1):
    return {
        "task_id": task_id, "state": state, "title": title,
        "updated_at": updated,
        "steps": [{"tool": "menu_action", "label": "Step",
                   "handle_id": f"h-{task_id}"}] * steps,
        "outcomes": list(outcomes),
    }


SUCCESS = [{"tool": "menu_action", "label": "Step",
            "status": "success"}]


class TestActivityModel(unittest.TestCase):
    def test_live_counts_verifying_pending_unknown(self):
        records = [
            _rec("1", "verifying"), _rec("2", "pending"),
            _rec("3", "running"), _rec("4", "mystery"),
            _rec("5", "completed"), "junk", None,
        ]
        counts = ra.headline_counts(records)
        self.assertEqual(counts["live"], 4)
        self.assertEqual(counts["total"], 5)
        self.assertEqual(
            ra.headline_line("in_progress", counts),
            "In progress — 4")

    def test_latest_finished_flattened(self):
        line = ra.headline_line(
            "history",
            {"finished": 1, "latest_finished": "A\nFinished — 99"})
        self.assertNotIn("\n", line)
        self.assertIn("A Finished — 99", line)

    def test_scheduled_aware_and_naive_mix(self):
        today = datetime.date(2026, 12, 18)
        line = ra.scheduled_line(
            [{"fire_at": "2026-12-18T23:00:00+00:00"},
             {"fire_at": "2026-12-19T08:00:00"}], today)
        self.assertIn("due today", line)

    def test_scheduled_past_next_and_overdue(self):
        today = datetime.date(2026, 12, 18)
        now = datetime.datetime(2026, 12, 18, 12, 0)
        line = ra.scheduled_line(
            [{"fire_at": "2026-12-17T09:00:00"},
             {"fire_at": "2026-12-18T09:00:00"},
             {"fire_at": "2026-12-18T17:00:00"}], today, now=now)
        self.assertIn("2 overdue", line)
        self.assertIn("1 due today", line)
        self.assertIn("next 17:00", line)
        self.assertNotIn("next 09:00", line)

    def test_fired_string_false_not_spoken(self):
        today = datetime.date(2026, 12, 18)
        line = ra.scheduled_line(
            [{"fire_at": "2026-12-18T09:00:00", "fired": "false"},
             "junk", None], today)
        self.assertEqual(line, "1 due today · next 09:00")

    def test_window_activity_limit_and_title_shapes(self):
        self.assertEqual(wa._clean_limit(float("inf")), 50)
        self.assertEqual(wa._clean_limit(True), 50)
        self.assertEqual(wa._clean_limit(10 ** 9), 500)
        entry = wa._normalise_entry(
            {"id": 7, "data": {"text": "A\nB " + "x" * 400},
             "ts": "2026-12-18\nforged"})
        self.assertNotIn("\n", entry["title"])
        self.assertLessEqual(len(entry["title"]), 303)
        self.assertNotIn("\n", entry["when"])

    def test_pending_undo_ids_deduped_capped(self):
        fake = mock.Mock()
        fake.pending_undos.return_value = (
            ["a\nb", "a b", "c"] + [str(i) for i in range(100)])
        with mock.patch.object(wa, "_record_family",
                               return_value=fake):
            ids = wa.pending_undo_ids()
        self.assertEqual(ids[:2], ["a b", "c"])
        self.assertLessEqual(len(ids), 50)


try:
    from PySide6.QtWidgets import (
        QApplication, QLabel, QListWidget, QPushButton, QTextEdit,
        QVBoxLayout, QWidget)
    from gui.window_memory_activity import MemoryActivityMixin
    from gui.window_memory_learned import MemoryLearnedMixin
    from gui.window_pages_activity import PagesActivityMixin
    _QT = True
except Exception:
    _QT = False


@unittest.skipUnless(_QT, "Qt unavailable")
class TestActivityRefresh(unittest.TestCase):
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
        fake._mission_log_list.currentItemChanged.connect(
            fake._on_mission_log_selected)
        fake._mission_log_trace = mock.Mock()
        fake._activity_headlines = {
            name: {"line": QLabel("", fake)}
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
        fake._refresh_reminders = lambda: None
        fake._fit_activity_tabs_height = lambda: None
        fake._fit_activity_tabs_height_later = lambda: None
        fake._update_activity_recovery_offer = lambda records: None
        fake._update_activity_away_report_offer = lambda: None
        fake._mission_rail = None
        ledger = mock.Mock()
        ledger.all_records.return_value = records
        patcher = mock.patch.object(
            facade, "TaskLedger", return_value=ledger)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(fake.deleteLater)
        return fake

    def test_pending_and_unknown_show_in_progress(self):
        fake = self._fake([
            _rec("1", "pending", "Queued job"),
            _rec("2", "mystery", "Odd job"),
            _rec("3", "verifying", "Checking job"),
            _rec("4", "completed", "Done job", outcomes=SUCCESS),
        ])
        fake._refresh_activity_tabs()
        self.assertEqual(fake._activity_in_progress_list.count(), 3)
        self.assertEqual(
            fake._activity_headlines["in_progress"]["line"].text(),
            "In progress — 3")

    def test_history_counts_respect_time_filter(self):
        old = (datetime.datetime.now(datetime.timezone.utc)
               - datetime.timedelta(days=60)).isoformat()
        fake = self._fake([
            _rec("1", "completed", "Old", updated=old,
                 outcomes=SUCCESS),
            _rec("2", "failed", "New",
                 updated=datetime.datetime.now(
                     datetime.timezone.utc).isoformat()),
        ])
        fake._history_days = 7
        fake._refresh_activity_tabs()
        done_btn = fake.findChild(QPushButton, "historyFilter-Done")
        failed_btn = fake.findChild(
            QPushButton, "historyFilter-Failed")
        self.assertEqual(done_btn.text(), "Done")
        self.assertEqual(failed_btn.text(), "Failed (1)")
        self.assertEqual(fake._activity_history_list.count(), 1)

    def test_history_empty_filter_wording(self):
        fake = self._fake([
            _rec("1", "completed", "Done job", outcomes=SUCCESS)])
        fake._history_state = "Failed"
        fake._refresh_activity_tabs()
        widget = fake._activity_history_list.itemWidget(
            fake._activity_history_list.item(0))
        texts = [lbl.text() for lbl in widget.findChildren(QLabel)]
        self.assertTrue(any(
            "match this filter" in t for t in texts), texts)

    def test_mission_running_filter_includes_live_variants(self):
        fake = self._fake([
            _rec("1", "verifying", "Checking"),
            _rec("2", "pending", "Queued"),
            _rec("3", "completed", "Done", outcomes=SUCCESS),
        ])
        fake._mission_log_state = "Running"
        fake._refresh_activity_tabs()
        self.assertEqual(fake._mission_log_list.count(), 2)

    def test_mission_detail_refreshes_and_filter_message(self):
        records = [_rec("1", "running", "First title")]
        fake = self._fake(records)
        fake._refresh_activity_tabs()
        fake._mission_log_list.setCurrentRow(0)
        self.assertIn("First title",
                      fake._mission_log_detail.toPlainText())
        records[0] = _rec("1", "running", "Second title")
        fake._refresh_activity_tabs()
        self.assertIn("Second title",
                      fake._mission_log_detail.toPlainText())
        fake._mission_log_state = "Done"
        fake._refresh_activity_tabs()
        self.assertIn("outside the current filter",
                      fake._mission_log_detail.toPlainText())

    def test_sort_mixed_offsets(self):
        fake = self._fake([
            _rec("old", "running", "Old",
                 updated="2026-12-18T10:00:00+05:30"),
            _rec("new", "running", "New",
                 updated="2026-12-18T06:00:00Z"),
            _rec("bad", "running", "Bad", updated="not-a-date"),
        ])
        fake._refresh_activity_tabs()
        from PySide6.QtCore import Qt
        titles = []
        for i in range(fake._mission_log_list.count()):
            data = fake._mission_log_list.item(i).data(
                Qt.ItemDataRole.UserRole)
            titles.append(data.get("title"))
        self.assertEqual(titles, ["New", "Old", "Bad"])

    def test_history_undo_prefers_compensations(self):
        fake = self._fake([])
        lst = QListWidget(fake)
        record = _rec("1", "completed", "Done", outcomes=SUCCESS)
        from gui.task_state import render_task
        rows = [
            {"handle_id": "h-1", "compensations": []},
            {"handle_id": "h-1",
             "compensations": [{"tool": "undo_it"}]},
        ]
        fake._add_history_row(lst, record, render_task(record), rows)
        widget = lst.itemWidget(lst.item(0))
        texts = [b.text() for b in widget.findChildren(QPushButton)]
        self.assertIn("Undo", texts)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestTimelineAndSubpages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _timeline_fake(self):
        class Fake(QWidget, MemoryLearnedMixin):
            pass

        fake = Fake()
        body = QWidget(fake)
        fake._scheduled_timeline_layout = QVBoxLayout(body)
        fake._scheduled_timeline_spine = mock.Mock()
        fake._routine_next_text = lambda routine: "next"
        self.addCleanup(fake.deleteLater)
        return fake

    def _labels(self, fake):
        out = []
        layout = fake._scheduled_timeline_layout
        for i in range(layout.count()):
            widget = layout.itemAt(i).widget()
            if widget is None:
                continue
            out.append(widget.text() if isinstance(widget, QLabel)
                       else "row")
        return out

    def test_timeline_earlier_group_and_bad_epochs(self):
        import voice_assistant.core.gui_facade as facade
        fake = self._timeline_fake()
        yesterday = (datetime.datetime.now()
                     - datetime.timedelta(days=1)).timestamp()
        rows = [
            {"label": "a", "message": "Old", "fired": False,
             "fire_at_epoch": yesterday, "fire_at": "yesterday"},
            {"label": "b", "message": "Bad", "fired": "false",
             "fire_at_epoch": float("inf"), "fire_at": "never"},
            {"label": "c", "message": "Bool", "fired": False,
             "fire_at_epoch": True, "fire_at": "epoch"},
        ]
        sched = mock.Mock()
        sched.get_all_reminders_with_epoch.return_value = rows
        planner = mock.Mock()
        planner.get_routines.return_value = []
        with mock.patch.object(facade, "scheduler", sched), \
                mock.patch.object(facade, "planner", planner):
            fake._rebuild_scheduled_timeline()
        labels = self._labels(fake)
        self.assertIn("EARLIER", labels)
        self.assertIn("NO TIME SET", labels)
        self.assertNotIn("THIS WEEK", labels)

    def test_timeline_read_failure_not_empty(self):
        import voice_assistant.core.gui_facade as facade
        fake = self._timeline_fake()
        sched = mock.Mock()
        sched.get_all_reminders_with_epoch.side_effect = RuntimeError(
            "store gone")
        planner = mock.Mock()
        planner.get_routines.return_value = []
        with mock.patch.object(facade, "scheduler", sched), \
                mock.patch.object(facade, "planner", planner):
            fake._rebuild_scheduled_timeline()
        labels = self._labels(fake)
        self.assertTrue(any("could not be read" in t
                            for t in labels), labels)

    def test_calls_unknown_direction(self):
        from gui.window_pages_views import PagesViewsMixin

        class Fake(QWidget, PagesViewsMixin):
            pass

        fake = Fake()
        fake._resolved_theme = None
        fake._on_views_call_picked = lambda call_id: None
        self.addCleanup(fake.deleteLater)
        card = fake._build_views_call_card(
            {"number": "123", "direction": "sideways",
             "outcome": "done", "started": 0, "ended": 60})
        texts = [lbl.text() for lbl in card.findChildren(QLabel)]
        self.assertTrue(any("Unknown direction" in t
                            for t in texts), texts)

    def test_doctor_export_private_fail_closed_and_overwrite(self):
        import voice_assistant.core.gui_facade as facade
        from gui.doctor_page import DoctorPage

        page = DoctorPage.__new__(DoctorPage)
        QWidget.__init__(page)
        self.addCleanup(page.deleteLater)
        page._last_report_text = "report body"
        page._last_report_ok = False
        page._last_report_stamp = "18 Dec 2026, 22:00:00"
        page.export_result = QLabel("", page)
        broken = mock.Mock()
        broken.private_mode_on.side_effect = RuntimeError("nope")
        with mock.patch.object(facade, "private_mode", broken):
            page._on_export_clicked()
        self.assertIn("blocked", page.export_result.text())
        public = mock.Mock()
        public.private_mode_on.return_value = False
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "report.txt"
            target.write_text("old", encoding="utf-8")
            with mock.patch.object(facade, "private_mode", public), \
                    mock.patch(
                        "gui.doctor_page.HudDialog.pick_file",
                        return_value=str(target)):
                page._on_export_clicked()
            self.assertEqual(target.read_text(encoding="utf-8"),
                             "report body")
            self.assertIn("Partial report from a failed run",
                          page.export_result.text())
            self.assertIn("replaced the existing file",
                          page.export_result.text())


if __name__ == "__main__":
    unittest.main()
