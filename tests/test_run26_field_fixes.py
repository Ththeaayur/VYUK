"""Run #26 field fixes (2026-12-08, owner's first real-PC run).

Source-level regressions for the three fixes that need a real
Windows PC to see, so the Linux gate pins the behaviour in the
source instead of pretending to run it:

- closeEvent quits: closing the main window must quit the app.
  The mini orb defaults ON, so without this the process stays
  alive invisibly, holds the single-instance lock, and the next
  launch can only show "already running".
- Dictation refusal dedupes: one "Connect first" line, not one
  per tap.
- Home diagnostic reaches a file: the installed app is built
  with console=False, so the [home-chat] print goes nowhere;
  the diag line and the layout dump must be written to %TEMP%.
"""

import re
import unittest
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent


def _read(rel):
    return (TREE / rel).read_text(encoding="utf-8")


class CloseQuitsTests(unittest.TestCase):
    def test_shell_frame_close_event_quits(self):
        src = _read("gui/window_shell_frame.py")
        m = re.search(r"def closeEvent\(self, event\):(.*?)\n    def ",
                      src, re.S)
        self.assertIsNotNone(m, "ShellFrameMixin needs closeEvent")
        body = m.group(1)
        self.assertIn("mini_orb", body)
        self.assertIn("tray", body)
        self.assertIn("QApplication.quit()", body)
        self.assertIn("event.accept()", body)


class DictationDedupeTests(unittest.TestCase):
    def test_toggle_checks_last_system_line_first(self):
        src = _read("gui/window_chat_thread.py")
        self.assertIn("def _last_system_line_is", src)
        m = re.search(
            r"if on and live_session\.is_connected is not True:(.*?)\n"
            r"            self\._dictation_mode = on",
            src, re.S)
        self.assertIsNotNone(m, "dictation refusal block not found")
        block = m.group(1)
        self.assertIn("_last_system_line_is", block)
        self.assertIn("Connect first", block)

    def test_last_system_line_scans_for_system_line_label(self):
        src = _read("gui/window_chat_thread.py")
        m = re.search(r"def _last_system_line_is\(self, text.*?\):"
                      r"(.*?)\n    def ", src, re.S)
        self.assertIsNotNone(m, "_last_system_line_is not found")
        body = m.group(1)
        self.assertIn('"systemLine"', body)
        self.assertIn("chat_layout", body)


class DiagnosticToFileTests(unittest.TestCase):
    def test_home_chat_diag_writes_files(self):
        src = _read("gui/window_home_hud.py")
        self.assertIn("vyuk-home-chat-diag.txt", src)
        self.assertIn("vyuk-layout-dump.txt", src)
        self.assertIn("def _home_layout_dump", src)

    def test_layout_dump_names_large_visible_widgets(self):
        src = _read("gui/window_home_hud.py")
        m = re.search(r"def _home_layout_dump\(self\):(.*?)\n    def ",
                      src, re.S)
        self.assertIsNotNone(m, "_home_layout_dump not found")
        body = m.group(1)
        self.assertIn("isVisible", body)
        self.assertIn("objectName", body)
        self.assertIn("geometry", body)


if __name__ == "__main__":
    unittest.main()
