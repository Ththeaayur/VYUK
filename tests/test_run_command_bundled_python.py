import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.brain import proof_chains as pc
from core.desktop import control_shell as cs

BUNDLED = Path(r"C:\Program Files\VYUK\_internal\python\python.exe")


def _rewrite(command, frozen=True, bundled=BUNDLED):
    with mock.patch.object(sys, "frozen", frozen, create=True), \
            mock.patch.object(pc, "bundled_python_path",
                              return_value=bundled):
        return cs._rewrite_bundled_python(command)


class TestBundledPythonRewrite(unittest.TestCase):
    def test_frozen_bundled_rewrites_python(self):
        self.assertEqual(
            _rewrite("python game.py"),
            f'"{BUNDLED}" game.py')

    def test_frozen_bundled_rewrites_variants(self):
        for lead in ("python3", "py", "python.exe", "PYTHON",
                     "Py.EXE"):
            self.assertEqual(
                _rewrite(f"{lead} game.py"),
                f'"{BUNDLED}" game.py', lead)

    def test_args_preserved(self):
        self.assertEqual(
            _rewrite('python -m http.server 8000 --bind "a b"'),
            f'"{BUNDLED}" -m http.server 8000 --bind "a b"')

    def test_py_version_selector_dropped(self):
        self.assertEqual(
            _rewrite("py -3 game.py"), f'"{BUNDLED}" game.py')
        self.assertEqual(
            _rewrite("py -3.12-64 game.py"),
            f'"{BUNDLED}" game.py')

    def test_leading_space_kept(self):
        self.assertEqual(
            _rewrite("  python game.py"),
            f'  "{BUNDLED}" game.py')

    def test_frozen_without_bundled_untouched(self):
        self.assertEqual(
            _rewrite("python game.py", bundled=None),
            "python game.py")

    def test_source_checkout_untouched(self):
        self.assertEqual(
            _rewrite("python game.py", frozen=False),
            "python game.py")

    def test_non_python_untouched(self):
        for command in ("echo python game.py",
                        "pythonw game.py",
                        "mypython game.py",
                        r"C:\Python312\python.exe game.py",
                        "dir && python game.py"):
            self.assertEqual(_rewrite(command), command, command)

    def test_run_command_spawns_rewritten(self):
        seen = {}

        def fake_spawn(command, cwd=None, **kwargs):
            seen["command"] = command
            raise RuntimeError("stop here")

        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(pc, "bundled_python_path",
                                  return_value=BUNDLED), \
                mock.patch.object(cs, "_spawn_shell", fake_spawn):
            result = cs.run_command("python game.py")
        self.assertEqual(seen["command"], f'"{BUNDLED}" game.py')
        self.assertIn("Could not run command", result)


if __name__ == "__main__":
    unittest.main()
