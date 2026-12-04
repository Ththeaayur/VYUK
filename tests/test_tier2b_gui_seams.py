"""Tier 2 Group B — source pins for the GUI seam fixes.

- _on_autostart_toggled must be defined exactly once across the
  MainWindow mixins (the presence copy was dead code: the Settings
  mixin's lifecycle version wins the MRO).
- The Tier 2 Group B facade seams must exist in core/gui_facade.py.
"""

import ast
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _method_defs(path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [n.name for n in ast.walk(tree)
            if isinstance(n, ast.FunctionDef)]


class TestNoDuplicateAutostartHandler(unittest.TestCase):
    def test_on_autostart_toggled_defined_once(self):
        found = []
        for name in ("gui/window_memory_presence.py",
                     "gui/window_settings_privacy.py"):
            path = ROOT / name
            count = _method_defs(path).count("_on_autostart_toggled")
            if count:
                found.append((name, count))
        total = sum(c for _, c in found)
        self.assertEqual(
            total, 1,
            f"_on_autostart_toggled must have exactly one definition, "
            f"found {found} (the Settings/lifecycle one wins the MRO; "
            f"a second copy is dead code)")


class TestTier2BFacadeSeams(unittest.TestCase):
    def test_facade_seams_exist(self):
        import sys
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        # Direct import (not the voice_assistant alias): the
        # WindowBase harness leaves a stubbed alias behind in
        # sys.modules after a GUI test, so the alias import is
        # order-dependent. core.gui_facade is the same module.
        import core.gui_facade as facade
        for name in ("browser_control_opted_in",
                     "browser_control_is_connected",
                     "load_event_plans",
                     "save_routine_records",
                     "screen_watch_start_phrases"):
            self.assertTrue(callable(getattr(facade, name, None)),
                            f"gui_facade.{name} missing")


if __name__ == "__main__":
    unittest.main()
