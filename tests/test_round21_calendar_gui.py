from __future__ import annotations

import datetime
import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QDate, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QDateTimeEdit,
        QLabel,
        QLineEdit,
        QPushButton,
    )
    _QT = True
except Exception:
    _QT = False

from tests.test_ui_p3 import P3WindowBase, _pump, _show


def _dt(day, hour, minute=0):
    return datetime.datetime(day.year, day.month, day.day, hour, minute)


@unittest.skipUnless(_QT, "Qt unavailable")
class CalendarGuiExhaustiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._base = P3WindowBase("setUp")
        cls._base.setUp()
        cls.window = cls._base.window
        cls.app = cls._base.app
        cls.window.resize(1200, 800)
        cls.window.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls._base.tearDown()

    def setUp(self):
        self.w = type(self).window
        self.base = type(self)._base
        self.today = datetime.date.today()
        self.base._set_private_mode(False)
        self.base._set_google_connected(True)
        self.base._fake_events[:] = [
            {"id": "evt-1", "title": "Dentist",
             "start": _dt(self.today, 10), "location": "Clinic"},
            {"id": "evt-2", "title": "Standup",
             "start": _dt(self.today, 10)},
            {"id": "evt-3", "title": "All-day planning",
             "start": _dt(self.today, 0), "all_day": True},
            {"id": "evt-4", "title": "Tomorrow sync",
             "start": _dt(self.today + datetime.timedelta(days=1), 9)},
        ]
        self.base._gs_calls.clear()
        _show(self.w, 8)
        self.w._views_calendar_drawer.hide()
        self.w._views_agenda_day = None
        self.w._views_calendar_selected_date = self.today
        self.w._views_calendar_page_date = self.today.replace(day=1)
        if self.w._views_calendar_tabs.currentIndex() != 0:
            self.w._views_calendar_tabs.setCurrentIndex(0)
        self.w._refresh_calendar_page()
        _pump()

    def tearDown(self):
        self.base._set_private_mode(False)
        self.base._set_google_connected(True)

    def _drawer_buttons(self, text):
        return [b for b in self.w._views_calendar_drawer.findChildren(
            QPushButton) if b.text() == text]

    def test_period_label_names_month_week_agenda_and_timezone(self):
        label = self.w._views_calendar_period
        self.assertIn(self.today.strftime("%B %Y"), label.text())
        self.assertIn("local time", label.text())
        self.w._views_calendar_tabs.setCurrentIndex(1)
        _pump()
        monday = self.today - datetime.timedelta(
            days=self.today.weekday())
        sunday = monday + datetime.timedelta(days=6)
        self.assertIn(str(monday.day), label.text())
        self.assertIn(sunday.strftime("%Y"), label.text())
        self.w._views_calendar_tabs.setCurrentIndex(2)
        _pump()
        self.w._views_agenda_today.click()
        _pump()
        self.assertIn(self.today.strftime("%d %B %Y"), label.text())

    def test_navigation_bounds_never_crash(self):
        w = self.w
        w._views_calendar_page_date = datetime.date(2100, 12, 1)
        w._views_calendar_selected_date = datetime.date(2100, 12, 15)
        w._refresh_calendar_page()
        self.assertFalse(w._views_calendar_next.isEnabled())
        w._views_cal_step(1)
        self.assertEqual(w._views_calendar_page_date,
                         datetime.date(2100, 12, 1))
        w._views_calendar_page_date = datetime.date(1900, 1, 1)
        w._views_calendar_selected_date = datetime.date(1900, 1, 15)
        w._refresh_calendar_page()
        self.assertFalse(w._views_calendar_prev.isEnabled())
        w._views_cal_step(-1)
        self.assertEqual(w._views_calendar_page_date,
                         datetime.date(1900, 1, 1))
        w._views_calendar_view = "Week"
        w._views_calendar_selected_date = datetime.date(2100, 12, 31)
        w._views_cal_step(1)
        self.assertEqual(w._views_calendar_selected_date,
                         datetime.date(2100, 12, 31))
        w._views_calendar_selected_date = datetime.date(1900, 1, 1)
        w._views_cal_step(-1)
        self.assertEqual(w._views_calendar_selected_date,
                         datetime.date(1900, 1, 1))
        w._views_calendar_view = "Agenda"
        w._views_agenda_day = datetime.date(2100, 12, 31)
        w._views_cal_step(1)
        self.assertEqual(w._views_agenda_day,
                         datetime.date(2100, 12, 31))
        self.assertEqual(
            w._views_agenda_date.minimumDate().toPython(),
            datetime.date(1900, 1, 1))
        self.assertEqual(
            w._views_agenda_date.maximumDate().toPython(),
            datetime.date(2100, 12, 31))

    def test_agenda_today_after_show_all_refilters(self):
        w = self.w
        w._views_calendar_tabs.setCurrentIndex(2)
        _pump()
        w._views_agenda_all.click()
        _pump()
        self.assertIsNone(w._views_agenda_day)
        w._views_agenda_today.click()
        _pump()
        self.assertEqual(w._views_agenda_day, self.today)
        self.assertIn("just that day",
                      w._views_agenda_filter_label.text())
        texts = [w._views_agenda_list.item(i).text()
                 for i in range(w._views_agenda_list.count())]
        self.assertFalse(any("Tomorrow sync" in t for t in texts))

    def test_header_today_in_agenda_resets_day_filter(self):
        w = self.w
        w._views_calendar_tabs.setCurrentIndex(2)
        _pump()
        other = self.today + datetime.timedelta(days=3)
        w._views_agenda_date.setDate(
            QDate(other.year, other.month, other.day))
        _pump()
        self.assertEqual(w._views_agenda_day, other)
        self.assertEqual(w._views_calendar_selected_date, other)
        w._views_calendar_today.click()
        _pump()
        self.assertEqual(w._views_agenda_day, self.today)
        self.assertEqual(w._views_calendar_selected_date, self.today)

    def test_agenda_step_syncs_selected_day(self):
        w = self.w
        w._views_calendar_tabs.setCurrentIndex(2)
        _pump()
        w._views_agenda_today.click()
        _pump()
        w._views_calendar_next.click()
        _pump()
        tomorrow = self.today + datetime.timedelta(days=1)
        self.assertEqual(w._views_agenda_day, tomorrow)
        self.assertEqual(w._views_calendar_selected_date, tomorrow)
        self.assertEqual(
            w._views_agenda_date.date().toPython(), tomorrow)

    def test_week_enter_opens_single_event(self):
        w = self.w
        tomorrow = self.today + datetime.timedelta(days=1)
        w._views_calendar_selected_date = tomorrow
        w._views_calendar_page_date = tomorrow.replace(day=1)
        w._views_calendar_tabs.setCurrentIndex(1)
        _pump()
        col = tomorrow.weekday() + 1
        w._views_week_table.setFocus()
        w._views_week_table.setCurrentCell(10, col)
        _pump()
        self.assertIn("Tomorrow sync",
                      w._views_week_table.item(10, col).text())
        w._views_calendar_drawer.hide()
        QTest.keyClick(w._views_week_table, Qt.Key.Key_Return)
        _pump()
        self.assertTrue(w._views_calendar_drawer.isVisible())
        labels = [x.text() for x in
                  w._views_calendar_drawer.findChildren(QLabel)]
        self.assertIn("Tomorrow sync", labels)

    def test_week_grouped_cell_opens_agenda_day(self):
        w = self.w
        w._views_calendar_tabs.setCurrentIndex(1)
        _pump()
        col = self.today.weekday() + 1
        item = w._views_week_table.item(11, col)
        self.assertIn("Dentist", item.text())
        self.assertIn("Standup", item.text())
        w._on_views_week_cell_clicked(11, col)
        _pump()
        self.assertEqual(w._views_calendar_view, "Agenda")
        self.assertEqual(w._views_agenda_day, self.today)
        texts = [w._views_agenda_list.item(i).text()
                 for i in range(w._views_agenda_list.count())]
        self.assertTrue(any("Dentist" in t for t in texts))
        self.assertTrue(any("Standup" in t for t in texts))

    def test_dense_week_cell_capped(self):
        w = self.w
        w._views_calendar_events = [
            {"id": str(i), "title": f"E{i}",
             "start": _dt(self.today, 10)} for i in range(60)]
        w._views_fill_week()
        _pump()
        col = self.today.weekday() + 1
        item = w._views_week_table.item(11, col)
        lines = item.text().splitlines()
        self.assertEqual(len(lines), 5)
        self.assertIn("+56 more", lines[-1])
        self.assertLess(w._views_week_table.rowHeight(11), 200)
        self.assertEqual(
            len(item.data(Qt.ItemDataRole.UserRole + 1)), 60)

    def test_dense_agenda_and_day_lists_capped_with_remainder(self):
        w = self.w
        w._views_calendar_events = [
            {"id": str(i), "title": f"E{i}",
             "start": _dt(self.today, 10)} for i in range(500)]
        w._views_agenda_day = None
        w._views_fill_agenda_list()
        _pump()
        self.assertEqual(w._views_agenda_list.count(), 201)
        self.assertIn("first 200 of 500",
                      w._views_agenda_list.item(200).text())
        w._views_fill_day_agenda()
        _pump()
        self.assertEqual(w._views_month_agenda.count(), 101)
        self.assertIn("first 100 of 500",
                      w._views_month_agenda.item(100).text())
        self.assertIn("500 events",
                      w._views_calendar_day_label.text())

    def test_month_cell_tooltip_and_accessible_description(self):
        w = self.w
        first = w._views_calendar_page_date.replace(day=1)
        grid_start = first - datetime.timedelta(days=first.weekday())
        offset = (self.today - grid_start).days
        item = w._views_month_table.item(offset // 7, offset % 7)
        self.assertIn("3 events", item.toolTip())
        self.assertIn("Dentist", item.toolTip())
        self.assertEqual(
            item.data(Qt.ItemDataRole.AccessibleDescriptionRole),
            item.toolTip())
        self.base._set_private_mode(True)
        w._refresh_calendar_page()
        _pump()
        item = w._views_month_table.item(offset // 7, offset % 7)
        self.assertIn("3 events", item.toolTip())
        self.assertNotIn("Dentist", item.toolTip())

    def test_conflicts_id_less_events_name_the_other(self):
        w = self.w
        events = [
            {"id": "", "title": "One", "start": _dt(self.today, 10)},
            {"id": "", "title": "Two", "start": _dt(self.today, 10)},
        ]
        conflicts = w._views_event_conflicts(events)
        self.assertIn("Two", conflicts[id(events[0])])
        self.assertIn("One", conflicts[id(events[1])])
        row = w._views_event_row(events[0], conflicts)
        self.assertIn("Two", row.text())
        self.assertNotIn("also starts at 10:00 AM: One", row.text())

    def test_suggest_replaces_and_keeps_event_duration(self):
        w = self.w
        event = {"id": "x", "title": "Long",
                 "start": _dt(self.today, 10),
                 "end": _dt(self.today, 13),
                 "event_start": _dt(self.today, 10),
                 "event_end": _dt(self.today, 13)}
        w._views_open_event_drawer(event, "reschedule")
        _pump()
        suggest = self._drawer_buttons("Suggest times")
        self.assertEqual(len(suggest), 1)
        suggest[0].click()
        _pump()
        suggest[0].click()
        _pump()
        use = [b for b in
               w._views_calendar_drawer.findChildren(QPushButton)
               if b.text().startswith("Use ")]
        self.assertEqual(len(use), 1)
        calls = [c for c in self.base._gs_calls
                 if c[0] == "find_free_slots"]
        self.assertTrue(calls)
        self.assertEqual(calls[-1][2], 180)
        use[0].click()
        _pump()
        edits = w._views_calendar_drawer.findChildren(QDateTimeEdit)
        start = edits[0].dateTime().toPython()
        end = edits[1].dateTime().toPython()
        self.assertEqual(end - start, datetime.timedelta(hours=3))

    def test_create_suggest_replaces(self):
        w = self.w
        w._views_calendar_add.click()
        _pump()
        suggest = self._drawer_buttons("Suggest times")
        self.assertEqual(len(suggest), 1)
        suggest[0].click()
        _pump()
        suggest[0].click()
        _pump()
        use = [b for b in
               w._views_calendar_drawer.findChildren(QPushButton)
               if b.text().startswith("Use ")]
        self.assertEqual(len(use), 1)

    def test_edit_prefills_description_and_discloses_not_carried(self):
        w = self.w
        event = {"id": "x", "title": "Long",
                 "start": _dt(self.today, 10),
                 "end": _dt(self.today, 11),
                 "description": "Bring notes", "location": "Room"}
        w._views_open_event_drawer(event, "edit")
        _pump()
        edits = w._views_calendar_drawer.findChildren(QLineEdit)
        values = [e.text() for e in edits]
        self.assertIn("Bring notes", values)
        labels = [x.text() for x in
                  w._views_calendar_drawer.findChildren(QLabel)]
        self.assertTrue(any("not" in t and "carried" in t
                            for t in labels))
        sentences = []
        w._views_confirm_write = (
            lambda tool, label, sentence:
            sentences.append(sentence) or False)
        try:
            receipt = QLabel("")
            w._views_cal_edit_save(
                event, "Long", "Bring notes", "Room", receipt)
        finally:
            del w._views_confirm_write
        self.assertTrue(sentences)
        self.assertIn("not carried over", sentences[0])

    def test_private_mode_refresh_reblanks_open_drawer(self):
        w = self.w
        event = {"id": "x", "title": "SecretTitle",
                 "start": _dt(self.today, 10),
                 "end": _dt(self.today, 11), "location": "HiddenRoom"}
        w._views_open_event_drawer(event, "detail")
        _pump()
        labels = [x.text() for x in
                  w._views_calendar_drawer.findChildren(QLabel)]
        self.assertIn("SecretTitle", labels)
        self.base._set_private_mode(True)
        w._refresh_calendar_page()
        _pump()
        labels = [x.text() for x in
                  w._views_calendar_drawer.findChildren(QLabel)]
        self.assertNotIn("SecretTitle", labels)
        self.assertNotIn("HiddenRoom", labels)
        self.assertIn("Private event", labels)

    def test_private_mode_refresh_closes_create_drawer(self):
        w = self.w
        w._views_calendar_add.click()
        _pump()
        self.assertTrue(w._views_calendar_drawer.isVisible())
        self.base._set_private_mode(True)
        w._refresh_calendar_page()
        _pump()
        self.assertFalse(w._views_calendar_drawer.isVisible())

    def test_is_connected_failure_keeps_last_known_state(self):
        w = self.w
        self.assertEqual(w._views_calendar_sync.text(), "Connected.")
        original = self.base._gs.is_connected

        def boom():
            raise RuntimeError("probe failed")

        self.base._gs.is_connected = boom
        try:
            w._refresh_calendar_page()
            _pump()
        finally:
            self.base._gs.is_connected = original
        self.assertEqual(w._views_calendar_sync.text(), "Connected.")
        self.assertGreater(w._views_agenda_list.count(), 1)

    def test_read_failure_names_stale_loaded_events(self):
        w = self.w
        original = self.base._gs.events_in_range

        def boom(start, end):
            raise RuntimeError("read failed")

        self.base._gs.events_in_range = boom
        try:
            w._refresh_calendar_page()
            _pump()
        finally:
            self.base._gs.events_in_range = original
        self.assertIn("last loaded events",
                      w._views_calendar_sync.text())
        self.assertTrue(w._views_calendar_add.isVisible())
        self.assertFalse(w._views_calendar_connect.isVisible())

    def test_reschedule_form_converts_aware_start_to_local(self):
        w = self.w
        utc_start = datetime.datetime(
            self.today.year, self.today.month, self.today.day,
            10, 0, tzinfo=datetime.timezone.utc)
        event = {"id": "x", "title": "Call", "start": utc_start,
                 "end": utc_start + datetime.timedelta(hours=1),
                 "event_start": utc_start,
                 "event_end": utc_start + datetime.timedelta(hours=1)}
        w._views_open_event_drawer(event, "reschedule")
        _pump()
        edits = w._views_calendar_drawer.findChildren(QDateTimeEdit)
        shown = edits[0].dateTime().toPython()
        expected = utc_start.astimezone().replace(tzinfo=None)
        self.assertEqual(shown, expected)
        labels = [x.text() for x in
                  w._views_calendar_drawer.findChildren(QLabel)]
        self.assertTrue(any(t.startswith("Times are local")
                            for t in labels))

    def test_every_calendar_control_exercised(self):
        w = self.w
        for index in (1, 2, 0):
            w._views_calendar_tabs.setCurrentIndex(index)
            _pump()
            self.assertEqual(w._views_calendar_stack.currentIndex(),
                             index)
        w._views_calendar_next.click()
        _pump()
        next_month = (self.today.replace(day=1)
                      + datetime.timedelta(days=32)).replace(day=1)
        self.assertEqual(w._views_calendar_page_date, next_month)
        w._views_calendar_prev.click()
        _pump()
        self.assertEqual(w._views_calendar_page_date,
                         self.today.replace(day=1))
        w._views_calendar_today.click()
        _pump()
        self.assertEqual(w._views_calendar_selected_date, self.today)
        first = w._views_calendar_page_date.replace(day=1)
        grid_start = first - datetime.timedelta(days=first.weekday())
        offset = (self.today - grid_start).days
        w._views_month_table.cellClicked.emit(
            offset // 7, offset % 7)
        _pump()
        self.assertEqual(w._views_calendar_selected_date, self.today)
        w._views_calendar_tabs.setCurrentIndex(2)
        _pump()
        w._views_agenda_show_all = w._views_agenda_all
        w._views_agenda_all.click()
        _pump()
        self.assertIsNone(w._views_agenda_day)
        refresh = [b for b in w.findChildren(QPushButton)
                   if b.text() == "Refresh" and b.isVisible()]
        self.assertTrue(refresh)
        refresh[0].click()
        _pump()
        self.assertEqual(w._views_calendar_sync.text(), "Connected.")


if __name__ == "__main__":
    unittest.main()
