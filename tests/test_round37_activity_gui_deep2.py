import datetime
import os
import pathlib
import sys
import tempfile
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
from gui.task_state import (
    latest_second_opinion_off_line, mission_state_for_record,
    render_task)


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


class TestActivityModelDeep2(unittest.TestCase):
    def test_state_and_status_case_normalised(self):
        counts = ra.headline_counts([
            _rec("1", " Completed ", outcomes=SUCCESS),
            _rec("2", "FAILED"),
            _rec("3", "Running"),
        ])
        self.assertEqual(counts["live"], 1)
        self.assertEqual(counts["finished"], 2)
        rendered = render_task(_rec(
            "1", "Completed",
            outcomes=[{"status": " Success "}]))
        self.assertEqual(rendered["state"], "Done")
        self.assertEqual(rendered["progress"], "1/1 steps done")

    def test_task_record_shapes_do_not_crash_or_forge(self):
        rendered = render_task({
            "state": "running", "title": "<b>Hi</b>\nState: Done",
            "steps": ["junk", {"label": "Real\nforged"}],
            "outcomes": [{"status": "success"},
                         {"status": "failure", "label": "ghost"},
                         {"status": "failure"}],
            "retries": [{"label": "x", "verdict": "not-met",
                         "strike": float("inf"),
                         "retried": "false"}],
        })
        self.assertEqual(rendered["state"], "Failed")
        self.assertNotIn("\n", rendered["title"])
        self.assertIn("Extra outcome records", rendered["details_text"])
        self.assertIn("strike 0", rendered["details_text"])
        self.assertIn("halted", rendered["details_text"])
        ghost = render_task(_rec(
            "1", "running", outcomes=SUCCESS + [
                {"status": "failure", "label": "ghost"}]))
        self.assertNotEqual(ghost["state"], "Failed")

    def test_details_bounded_with_remainder(self):
        rendered = render_task({
            "state": "completed",
            "steps": [{"label": f"s{i}"} for i in range(150)],
            "outcomes": [{"status": "success"}] * 150,
            "verification": [{"label": "v", "verdict": "met"}] * 80,
        })
        self.assertIn("50 more step(s)", rendered["details_text"])
        self.assertIn("30 more verification",
                      rendered["details_text"])
        self.assertLess(len(rendered["details_text"].splitlines()), 220)

    def test_mission_and_second_opinion_shapes(self):
        shaped = mission_state_for_record(
            {"state": "running", "steps": "abc",
             "outcomes": ["x"], "pending_approval": "false"},
            live_count=float("inf"))
        self.assertEqual(shaped["permission"], "none")
        self.assertEqual(shaped["steps_total"], 0)
        mapped = mission_state_for_record(
            {"state": " Running ", "title": "A\nB",
             "steps": [{}], "outcomes": [],
             "pending_approval": "false"}, live_count="3")
        self.assertEqual(mapped["permission"], "none")
        self.assertEqual(mapped["live_count"], 1)
        self.assertNotIn("\n", mapped["goal"])
        line = latest_second_opinion_off_line([
            {"updated_at": "2026-12-18T10:00:00+05:30",
             "second_opinion_off": {"line": "OLD"}},
            {"updated_at": "2026-12-18T06:00:00Z",
             "second_opinion_off": {"line": "NEW"}},
            {"kind": "Goal",
             "updated_at": "2026-12-19T06:00:00Z",
             "second_opinion_off": {"line": "GOAL"}},
        ])
        self.assertEqual(line, "NEW")

    def test_headline_and_reminder_shapes(self):
        self.assertEqual(
            ra.headline_line("in_progress",
                             {"live": "4", "waiting": None}),
            "Nothing in progress")
        self.assertEqual(
            ra.headline_line("history", {"finished": -2}),
            "Nothing finished yet")
        today = datetime.date(2026, 12, 18)
        now = datetime.datetime(2026, 12, 18, 12)
        self.assertEqual(
            ra.scheduled_line(
                [{"fire_at": "2026-12-18T99:99:00"}], today, now=now),
            "Nothing due today")
        epoch = datetime.datetime(2026, 12, 18, 17).timestamp()
        self.assertIn("next 17:00", ra.scheduled_line(
            [{"fire_at_epoch": epoch}], today, now=now))
        self.assertEqual(ra.progress_frac("2/0 steps"), "")
        self.assertEqual(ra.progress_frac("999/1 steps"), "")

    def test_window_activity_truth_and_caps(self):
        fake = mock.Mock()
        fake.verify_chain.return_value = "false"
        fake.execute_undo.return_value = {"ok": "false"}
        fake.read_activity.return_value = [
            {"data": {"text": str(i), "undoable": "false"}}
            for i in range(20)]
        with mock.patch.object(wa, "_record_family",
                               return_value=fake):
            self.assertFalse(wa.chain_status()["available"])
            self.assertFalse(wa.perform_undo("x")["ok"])
            feed = wa.activity_feed(5)
        self.assertEqual(len(feed["entries"]), 5)
        self.assertTrue(feed["truncated"])
        self.assertFalse(feed["entries"][0]["undoable"])
        self.assertIn("More records exist",
                      wa.render_feed_text(feed))
        text = wa.render_feed_text({
            "available": True,
            "entries": [{"title": "a\nforged", "undoable": "false"}]})
        self.assertEqual(text, "a forged")
        bad = wa.unified_feed(include="ledger")
        self.assertFalse(bad["available"])


try:
    from PySide6.QtCore import Qt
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
class TestActivityRefreshDeep2(unittest.TestCase):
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

    def test_case_states_and_non_list_ledger(self):
        fake = self._fake([
            _rec("1", "Completed", "Done job", outcomes=SUCCESS),
            _rec("2", "RUNNING", "Live job"),
        ])
        fake._refresh_activity_tabs()
        self.assertEqual(fake._activity_in_progress_list.count(), 1)
        self.assertEqual(fake._activity_history_list.count(), 1)
        fake2 = self._fake({"not": "a list"})
        fake2._refresh_activity_tabs()
        widget = fake2._activity_history_list.itemWidget(
            fake2._activity_history_list.item(0))
        texts = [lbl.text() for lbl in widget.findChildren(QLabel)]
        self.assertTrue(any("unavailable" in t for t in texts), texts)

    def test_filter_shapes_undated_and_caps(self):
        records = [
            _rec(str(i), "completed", f"Done {i}",
                 updated="not-a-date", outcomes=SUCCESS)
            for i in range(205)]
        fake = self._fake(records)
        fake._history_state = "banana"
        fake._history_days = float("inf")
        fake._refresh_activity_tabs()
        self.assertEqual(fake._activity_history_list.count(), 201)
        fake._history_days = 7
        fake._refresh_activity_tabs()
        widget = fake._activity_history_list.itemWidget(
            fake._activity_history_list.item(
                fake._activity_history_list.count() - 1))
        texts = [lbl.text() for lbl in widget.findChildren(QLabel)]
        self.assertTrue(any("undated" in t for t in texts), texts)

    def test_duplicate_task_selection_kept(self):
        records = [
            _rec("dup", "running", "First",
                 updated="2026-12-18T10:00:00"),
            _rec("dup", "running", "Second",
                 updated="2026-12-18T09:00:00"),
        ]
        fake = self._fake(records)
        fake._refresh_activity_tabs()
        fake._mission_log_list.setCurrentRow(1)
        self.assertIn("Second",
                      fake._mission_log_detail.toPlainText())
        fake._refresh_activity_tabs()
        self.assertEqual(fake._mission_log_list.currentRow(), 1)
        self.assertIn("Second",
                      fake._mission_log_detail.toPlainText())

    def test_history_undo_compensations_shape(self):
        fake = self._fake([])
        lst = QListWidget(fake)
        record = _rec("1", "completed", "Done", outcomes=SUCCESS)
        fake._add_history_row(
            lst, record, render_task(record),
            [{"handle_id": "h-1", "compensations": "false"}])
        widget = lst.itemWidget(lst.item(0))
        texts = [b.text() for b in widget.findChildren(QPushButton)]
        self.assertNotIn("Undo", texts)

    def test_mission_trace_bounds_and_not_run(self):
        fake = self._fake([])
        trace = mock.Mock()
        fake._fill_mission_log_trace(trace, {
            "state": "Needs approval",
            "steps": [{"label": f"s{i}"} for i in range(70)],
            "outcomes": [None] * 70 + [{}] * 5,
            "verification": [{"label": "v", "verdict": "met"}] * 60,
        })
        texts = [call.args[1] for call in
                 trace.append_step.call_args_list]
        self.assertTrue(any("more step" in t for t in texts))
        self.assertTrue(any("extra outcome" in t for t in texts))
        self.assertTrue(any("not run" in t for t in texts))
        self.assertLessEqual(len(texts), 180)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestTimelineSubpagesDeep2(unittest.TestCase):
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
            out.extend(lbl.text()
                       for lbl in widget.findChildren(QLabel))
            if isinstance(widget, QLabel):
                out.append(widget.text())
        return out

    def test_timeline_shapes_off_and_time_truth(self):
        import voice_assistant.core.gui_facade as facade
        fake = self._timeline_fake()
        epoch = datetime.datetime.now().timestamp() + 3600
        rows = [{
            "label": "a", "message": "<b>Hi</b>", "fired": False,
            "repeat": "false", "fire_at_epoch": epoch,
            "fire_at": "1999-01-01 forged",
        }]
        sched = mock.Mock()
        sched.get_all_reminders_with_epoch.return_value = rows
        planner = mock.Mock()
        planner.get_routines.return_value = [
            {"name": "Off routine", "enabled": False}]
        planner.next_run.return_value = None
        with mock.patch.object(facade, "scheduler", sched), \
                mock.patch.object(facade, "planner", planner):
            fake._rebuild_scheduled_timeline()
        labels = self._labels(fake)
        self.assertIn("REMINDER", labels)
        self.assertNotIn("REMINDER · DAILY", labels)
        self.assertIn("ROUTINE · OFF", labels)
        self.assertIn("Off", labels)
        self.assertFalse(any("1999" in t for t in labels))
        title = [lbl for lbl in fake.findChildren(QLabel)
                 if lbl.text() == "<b>Hi</b>"]
        self.assertTrue(title)
        self.assertEqual(title[0].textFormat(),
                         Qt.TextFormat.PlainText)

    def test_timeline_non_list_and_group_cap(self):
        import voice_assistant.core.gui_facade as facade
        fake = self._timeline_fake()
        sched = mock.Mock()
        sched.get_all_reminders_with_epoch.return_value = {
            "not": "list"}
        planner = mock.Mock()
        planner.get_routines.return_value = [
            {"name": f"r{i}"} for i in range(55)]
        planner.next_run.return_value = None
        with mock.patch.object(facade, "scheduler", sched), \
                mock.patch.object(facade, "planner", planner):
            fake._rebuild_scheduled_timeline()
        labels = self._labels(fake)
        self.assertTrue(any("Reminders could not be read" in t
                            for t in labels), labels)
        self.assertTrue(any("5 more in No time set" in t
                            for t in labels), labels)

    def test_calls_card_and_when_truth(self):
        from gui.window_pages_views import (
            PagesViewsMixin, _views_call_when)

        class Fake(QWidget, PagesViewsMixin):
            pass

        fake = Fake()
        fake._resolved_theme = None
        fake._on_views_call_picked = lambda call_id: None
        self.addCleanup(fake.deleteLater)
        card = fake._build_views_call_card({
            "number": "<b>123</b>", "agent": "Agent\nforged",
            "direction": "out", "outcome": "completed",
            "started": True, "ended": 60})
        labels = card.findChildren(QLabel)
        self.assertTrue(all(
            lbl.textFormat() == Qt.TextFormat.PlainText
            for lbl in labels if lbl.text()))
        self.assertEqual(_views_call_when(True, None), "")
        start = datetime.datetime(2026, 12, 18, 10).timestamp()
        self.assertNotIn("9:00", _views_call_when(start, start - 3600))

    def test_calendar_conflicts_and_event_row(self):
        from gui.window_pages_views import PagesViewsMixin

        class Fake(QWidget, PagesViewsMixin):
            pass

        fake = Fake()
        fake._views_private_on = lambda: False
        self.addCleanup(fake.deleteLater)
        aware = datetime.datetime(
            2026, 12, 18, 10, tzinfo=datetime.timezone.utc)
        naive = aware.astimezone().replace(tzinfo=None)
        events = [
            {"id": "1", "title": "<b>A</b>", "start": aware,
             "all_day": "false"},
            {"id": "2", "title": "B", "start": naive},
            "junk",
        ]
        conflicts = fake._views_event_conflicts(events)
        self.assertIn("1", conflicts)
        self.assertIn("2", conflicts)
        item = fake._views_event_row(events[0], conflicts)
        self.assertIn("&lt;b&gt;A&lt;/b&gt;", item.text())
        self.assertNotIn("All day", item.text())

    def test_doctor_export_truth_and_tmp_symlink(self):
        import voice_assistant.core.gui_facade as facade
        from gui.doctor_page import DoctorPage

        page = DoctorPage.__new__(DoctorPage)
        QWidget.__init__(page)
        self.addCleanup(page.deleteLater)
        page._last_report_text = "report body"
        page._last_report_ok = "false"
        page._last_report_scope = "scope\nforged"
        page._last_report_stamp = "today\nforged"
        page.export_result = QLabel("", page)
        public = mock.Mock()
        public.private_mode_on.return_value = "false"
        with mock.patch.object(facade, "private_mode", public):
            page._on_export_clicked()
        self.assertIn("blocked", page.export_result.text())
        public.private_mode_on.return_value = False
        with tempfile.TemporaryDirectory() as tmp:
            target = pathlib.Path(tmp) / "report.txt"
            victim = pathlib.Path(tmp) / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            os.symlink(victim, str(target) + ".vyuk-tmp")
            with mock.patch.object(facade, "private_mode", public), \
                    mock.patch(
                        "gui.doctor_page.HudDialog.pick_file",
                        return_value=str(target)):
                page._on_export_clicked()
            self.assertEqual(victim.read_text(encoding="utf-8"),
                             "keep")
            self.assertEqual(target.read_text(encoding="utf-8"),
                             "report body")
            self.assertIn("Partial report",
                          page.export_result.text())
            self.assertNotIn("\n", page.export_result.text())


if __name__ == "__main__":
    unittest.main()
