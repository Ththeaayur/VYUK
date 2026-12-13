import ast
import os
import pathlib
import sys
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if "voice_assistant" not in sys.modules:
    _pkg = types.ModuleType("voice_assistant")
    _pkg.__path__ = [str(_ROOT)]
    sys.modules["voice_assistant"] = _pkg

try:
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication, QMainWindow
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from gui.summon_window import SummonItem, SummonModel, SummonWindow
    from gui.window_shell_boot import ShellBootMixin
except Exception:
    QApplication = None


def _clamp_function():
    source = (_ROOT / "gui" / "window_shell_frame.py").read_text(
        encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) \
                and node.name == "_clamp_to_visible_screen":
            module = ast.Module(body=[node], type_ignores=[])
            namespace = {"QGuiApplication": QGuiApplication}
            exec(compile(module, "window_shell_frame.py", "exec"),
                 namespace)
            return namespace["_clamp_to_visible_screen"]
    raise AssertionError("clamp method missing")


class _BrokenSequence:
    skipped = False
    complete = True

    def skip(self):
        raise RuntimeError("skip broke")

    def report(self):
        raise RuntimeError("report broke")


class _Shell(ShellBootMixin):
    def __init__(self):
        self._boot_sequence = _BrokenSequence()
        self.boot_report = None


@unittest.skipIf(QApplication is None, "Qt unavailable")
class FirstOpenHardeningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_boot_skip_survives_broken_report(self):
        shell = _Shell()
        self.assertIsNone(shell._skip_boot_sequence())

    def test_boot_finish_survives_broken_report(self):
        shell = _Shell()
        shell._finish_boot_sequence()
        self.assertEqual(shell.boot_report, {})

    def test_offscreen_window_clamped_to_visible_screen(self):
        window = QMainWindow()
        window.resize(900, 700)
        window.move(100000, 100000)
        _clamp_function()(window)
        screen = self.app.primaryScreen()
        self.assertIsNotNone(screen)
        inter = screen.availableGeometry().intersected(
            window.frameGeometry())
        self.assertGreaterEqual(inter.width() * inter.height(),
                                200 * 120)
        window.close()

    def test_visible_window_not_moved_by_clamp(self):
        window = QMainWindow()
        window.resize(900, 700)
        window.move(10, 10)
        _clamp_function()(window)
        self.assertEqual(window.pos().x(), 10)
        self.assertEqual(window.pos().y(), 10)
        window.close()


    def test_summon_keyboard_dispatch_and_empty_state(self):
        model = SummonModel(tools=[
            SummonItem(kind="tool", title="open_app",
                       action_id="open_app"),
            SummonItem(kind="tool", title="play_music",
                       action_id="play_music"),
        ])
        window = SummonWindow(model)
        got = []
        window.dispatch_requested.connect(got.append)
        window.show()
        window.search.setFocus()
        self.app.sendEvent(window.search, QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Down,
            Qt.KeyboardModifier.NoModifier))
        self.app.sendEvent(window.search, QKeyEvent(
            QEvent.Type.KeyPress, Qt.Key.Key_Return,
            Qt.KeyboardModifier.NoModifier))
        self.assertEqual([item.title for item in got],
                         ["play_music"])
        window.search.setText("zzzz")
        self.assertEqual(window.list_widget.count(), 1)
        self.assertIn("No matches",
                      window.list_widget.item(0).text())
        window.close()


if __name__ == "__main__":
    unittest.main()
