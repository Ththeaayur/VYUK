import os
import pathlib
import subprocess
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
    from PySide6.QtWidgets import QApplication
    from gui.firstrun_g import BootCheck
    from gui.onboarding import OnboardingDialog
    from gui.window_shell_frame import ShellFrameMixin
    from gui.window_widgets_splash import SplashIgnition
except Exception:
    QApplication = None


class RegistryImportDeferralTests(unittest.TestCase):
    def test_main_window_import_does_not_load_registry(self):
        code = (
            "import sys, types, pathlib\n"
            "root = pathlib.Path.cwd()\n"
            "pkg = types.ModuleType('voice_assistant')\n"
            "pkg.__path__ = [str(root)]\n"
            "sys.modules['voice_assistant'] = pkg\n"
            "import voice_assistant.gui.main_window\n"
            "bad = [k for k in sys.modules if "
            "k.endswith('tools_registry') or "
            "'tools_handlers' in k]\n"
            "print('REGISTRY_MODULES', bad)\n"
            "print('MODULE_COUNT', len(sys.modules))\n"
        )
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        proc = subprocess.run(
            [sys.executable, "-c", code], cwd=str(_ROOT), env=env,
            capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stderr[-2000:])
        self.assertIn("REGISTRY_MODULES []", proc.stdout)


@unittest.skipIf(QApplication is None, "Qt unavailable")
class LazyFeatureCardsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_feature_cards_resolve_and_cache(self):
        cards = OnboardingDialog.FEATURE_CARDS
        self.assertEqual(len(cards), 6)
        self.assertIn("built-in skills", cards[0][1])
        self.assertIs(cards, OnboardingDialog.FEATURE_CARDS)


@unittest.skipIf(QApplication is None, "Qt unavailable")
class SplashRailHonestyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_ok_line_names_what_was_actually_proved(self):
        splash = SplashIgnition(reduced_motion=True)
        splash.set_checks([
            BootCheck("LINK", True, "Cloud key present"),
            BootCheck("MIC", True, "2 input(s) found"),
            BootCheck("VOICE", False, "No voice ready yet"),
            BootCheck("MODE", True, "Cloud brain"),
        ])
        lines = splash.check_lines()
        self.assertEqual(lines[0], "LINK · Ready — Cloud key present")
        self.assertEqual(lines[1], "MIC · Ready — 2 input(s) found")
        self.assertEqual(lines[2], "VOICE · FAULT: No voice ready yet")
        self.assertEqual(lines[3], "MODE · Ready — Cloud brain")
        splash.close()

    def test_unresolved_line_never_claims_ready(self):
        splash = SplashIgnition(reduced_motion=True)
        splash.set_checks([])
        for line in splash.check_lines():
            self.assertIn("Starting", line)
            self.assertNotIn("Ready", line)
        splash.close()

    def test_bootcheck_line_matches_rail(self):
        check = BootCheck("LINK", True, "Cloud key present")
        self.assertEqual(check.line(), "LINK · Ready — Cloud key present")
        bare = BootCheck("LINK", True, "")
        self.assertEqual(bare.line(), "LINK · Ready")


@unittest.skipIf(QApplication is None, "Qt unavailable")
class RegistryPreloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_preload_reaches_ready_and_is_idempotent(self):
        shell = types.SimpleNamespace(
            _registry_preload_state="pending",
            _registry_preload_error=None)
        ShellFrameMixin._start_registry_preload(shell)
        deadline = time.time() + 120
        while shell._registry_preload_state == "loading":
            if time.time() > deadline:
                self.fail("registry preload did not finish")
            time.sleep(0.05)
        self.assertEqual(shell._registry_preload_state, "ready")
        self.assertIsNone(shell._registry_preload_error)
        ShellFrameMixin._start_registry_preload(shell)
        self.assertEqual(shell._registry_preload_state, "ready")
        from voice_assistant.core.gui_facade import tools
        self.assertGreaterEqual(len(tools.get_declarations()), 900)


if __name__ == "__main__":
    unittest.main()
