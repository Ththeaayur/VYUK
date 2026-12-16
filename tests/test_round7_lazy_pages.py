import os
import pathlib
import sys
import time
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "voice_assistant" not in sys.modules:
    _pkg = types.ModuleType("voice_assistant")
    _pkg.__path__ = [str(_ROOT)]
    sys.modules["voice_assistant"] = _pkg

try:
    from PySide6.QtCore import QObject
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QComboBox,
        QLabel,
        QLineEdit,
        QPushButton,
        QStackedWidget,
        QWidget,
    )
    from gui.window_shell_sidebar import ShellSidebarMixin
    from gui.window_shell_briefing import ShellBriefingMixin
    from gui.window_memory_learned import MemoryLearnedMixin
except Exception:
    QApplication = None


@unittest.skipIf(QApplication is None, "Qt unavailable")
class LazyPageUnitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def _bare_window(self):
        shown = []

        class _Base:
            def _show_page(self, index):
                shown.append(index)
                self.pages.setCurrentIndex(index)

        class _Win(ShellSidebarMixin, _Base):
            def __init__(self):
                self.pages = QStackedWidget()
                self._lazy_page_builders = {}
                self._built_page_indices = {0}
                home = QWidget()
                self.pages.addWidget(home)
                for index in (1, 2):
                    placeholder = QWidget()
                    placeholder.setObjectName("lazyPagePlaceholder")
                    placeholder.setProperty("vyuk_lazy_page", index)
                    self.pages.addWidget(placeholder)
                    self._lazy_page_builders[index] = (
                        f"Page{index}", f"_build_page_{index}")
                self.build_calls = []

            def _build_page_1(self):
                self.build_calls.append(1)
                page = QWidget()
                page.setObjectName("realPage1")
                return page

            def _build_page_2(self):
                self.build_calls.append(2)
                raise RuntimeError("builder broke")

        return _Win(), shown

    def test_ensure_builds_once_in_same_slot(self):
        win, _shown = self._bare_window()
        placeholder = win.pages.widget(1)
        page = win._ensure_page(1)
        self.assertEqual(win.pages.count(), 3)
        self.assertIs(win.pages.widget(1), page)
        self.assertEqual(page.objectName(), "realPage1")
        self.assertIsNot(page, placeholder)
        self.assertEqual(win._built_page_indices, {0, 1})
        again = win._ensure_page(1)
        self.assertIs(again, page)
        self.assertEqual(win.build_calls, [1])

    def test_ensure_preserves_current_index(self):
        win, _shown = self._bare_window()
        win.pages.setCurrentIndex(0)
        win._ensure_page(1)
        self.assertEqual(win.pages.currentIndex(), 0)

    def test_builder_failure_degrades_to_placeholder_page(self):
        win, _shown = self._bare_window()
        page = win._ensure_page(2)
        self.assertIs(win.pages.widget(2), page)
        labels = [w.text() for w in page.findChildren(QLabel)]
        self.assertTrue(any("could not load" in t for t in labels))
        self.assertIn(2, win._built_page_indices)

    def test_show_page_ensures_before_super(self):
        win, shown = self._bare_window()
        win._show_page(1)
        self.assertEqual(shown, [1])
        self.assertEqual(win.pages.currentIndex(), 1)
        self.assertEqual(win.pages.widget(1).objectName(), "realPage1")

    def test_ensure_rejects_bad_index(self):
        win, _shown = self._bare_window()
        self.assertIsNone(win._ensure_page(99))
        self.assertIsNone(win._ensure_page("nope"))
        self.assertIsNone(win._ensure_page(-1))

    def test_voice_chip_not_wired_without_combos(self):
        class _Win(ShellBriefingMixin):
            pass

        win = _Win()
        win.voice_chip = QLabel()
        win._ensure_voice_chip_wiring()
        self.assertFalse(getattr(win, "_voice_chip_wired", False))
        self.assertEqual(win.voice_chip.text(), "Voice & language ▾")

    def test_refresh_reminders_refreshes_briefing_without_list(self):
        class _Win(MemoryLearnedMixin):
            def __init__(self):
                self.briefing_calls = 0

            def _refresh_briefing_from_reminders(self):
                self.briefing_calls += 1

        win = _Win()
        win._refresh_reminders()
        self.assertEqual(win.briefing_calls, 1)


@unittest.skipIf(QApplication is None, "Qt unavailable")
class LazyMainWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)
        from tests.test_journey_gui_path import TestGuiJourney

        cls.case = TestGuiJourney("test_open_home_palette_action_ledger")
        cls.case.setUp()
        from PySide6.QtCore import QSettings

        QSettings("NovaAI", "Nova").setValue("onboarded", True)
        from voice_assistant.gui.main_window import MainWindow

        start = time.process_time()
        cls.win = MainWindow()
        cls.ctor_cpu = time.process_time() - start
        cls.case._window = cls.win
        cls.initial_built = set(cls.win._built_page_indices)
        cls.initial_placeholders = sum(
            1 for i in range(cls.win.pages.count())
            if cls.win.pages.widget(i).objectName()
            == "lazyPagePlaceholder")
        cls.initial_children = len(cls.win.findChildren(QObject))
        audio_timer = getattr(cls.win, "audio_timer", None)
        if audio_timer is not None:
            audio_timer.stop()
        mini = getattr(cls.win, "mini_orb", None)
        if mini is not None:
            mini_timer = getattr(mini, "_timer", None)
            if mini_timer is not None:
                mini_timer.stop()
        cls.win.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls.case.tearDown()

    def test_01_only_home_built_at_construction(self):
        self.assertEqual(self.win.pages.count(), 15)
        self.assertEqual(self.initial_built, {0})
        self.assertEqual(self.initial_placeholders, 14)
        self.assertEqual(self.win.pages.currentIndex(), 0)

    def test_02_construction_cpu_budget(self):
        self.assertLess(self.ctor_cpu, 4.0)

    def test_03_settings_card_deep_link_builds_settings(self):
        self.assertNotIn(4, self.win._built_page_indices)
        self.win.show_settings_card("Voice")
        self.app.processEvents()
        self.assertIn(4, self.win._built_page_indices)
        self.assertEqual(self.win.pages.currentIndex(), 4)
        self.assertIsNotNone(getattr(self.win, "combo_voice", None))
        self.assertIsNotNone(getattr(self.win, "chk_sounds", None))

    def test_04_palette_lists_settings_cards(self):
        from gui.window_widgets_palette import CommandPalette

        palette = CommandPalette(self.win)
        labels = [c["label"] for c in palette._commands]
        self.assertIn("Go to Settings", labels)
        self.assertIn("Voice", labels)
        palette.deleteLater()

    def test_05_visiting_every_page_builds_all(self):
        for index in range(self.win.pages.count()):
            self.win._show_page(index)
            self.app.processEvents()
            self.assertEqual(self.win.pages.currentIndex(), index)
        self.assertEqual(self.win._built_page_indices, set(range(15)))
        placeholders = sum(
            1 for i in range(self.win.pages.count())
            if self.win.pages.widget(i).objectName()
            == "lazyPagePlaceholder")
        self.assertEqual(placeholders, 0)
        controls = 0
        for cls in (QPushButton, QLineEdit, QComboBox, QCheckBox):
            controls += len(self.win.findChildren(cls))
        self.assertGreaterEqual(controls, 400)
        self.assertGreater(
            len(self.win.findChildren(QObject)), self.initial_children)

    def test_06_revisit_does_not_rebuild(self):
        before = self.win.pages.widget(4)
        self.win._show_page(0)
        self.win._show_page(4)
        self.app.processEvents()
        self.assertIs(self.win.pages.widget(4), before)


if __name__ == "__main__":
    unittest.main()
