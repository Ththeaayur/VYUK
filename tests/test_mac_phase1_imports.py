"""Mac Phase 1 (Group A) — import safety on darwin.

Audit result: the transitive import closure of ``import main`` (708 files)
contains NO bare top-level win32-family import — every ``win32*`` /
``pythoncom`` / ``winreg`` / ``pywinauto`` / ``pycaw`` / ``comtypes`` import
and every ``ctypes.windll`` use sits inside a function. The five call paths
whose direct call used to raise a bare ``ModuleNotFoundError`` /
``AttributeError`` off-Windows now refuse honestly instead:

  * ``core.desktop.control_plus_helpers._uia_window`` — RuntimeError
  * ``core.desktop.uia_base._uia_window`` — RuntimeError
  * ``core.desktop.control_window._enum_windows`` (legacy body, reached
    only when the platform-backend seam fails) — RuntimeError
  * ``core.skills_display_settings._user32`` — RuntimeError
  * ``core.skills_hands3_window_manip._user32`` — RuntimeError

Windows behaviour is unchanged: each guard is ``if not _is_windows()``
and never fires on Windows. No real Mac exists for this phase, so these
tests run on Linux, where the guards key on ``sys.platform`` exactly as
they do on darwin (``sys.platform.startswith("win")`` is False on both).

Headless: ``QT_QPA_PLATFORM=offscreen`` is set before any Qt import.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import subprocess
import sys
import textwrap
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]

# Modules whose direct win32 call path was hardened in this phase: each
# used to raise ModuleNotFoundError (pywinauto) or AttributeError
# (ctypes.windll) when called off-Windows, and now raises an honest
# RuntimeError instead.
FIXED_MODULES = [
    "core.desktop.control_plus_helpers",
    "core.desktop.control_window",
    "core.desktop.uia_base",
    "core.skills_display_settings",
    "core.skills_hands3_window_manip",
]

# Every module in the ``import main`` closure that imports a win32-family
# module or touches ctypes.windll (verified by AST audit of the closure).
WIN32_MODULES = [
    "core.desktop.control_plus",
    "core.desktop.control_plus_desktop",
    "core.desktop.control_plus_helpers",
    "core.desktop.control_plus_volume_network",
    "core.desktop.cursor_ops",
    "core.desktop.volume_control",
    "core.input_guard",
    "core.presence",
    "core.skills_desktop_prefs",
    "core.skills_hands3_window_manip",
    "core.skills_media_audio",
    "core.skills_plus_apps_files",
    "core.skills_plus_voice_focus",
    "core.skills_system3_hardware",
    "core.skills_system3_power",
    "core.skills_system6_diag",
    "core.skills_system_apps_startup",
    "core.skills_system_bench",
    "core.skills_system_env_disk",
    "core.skills_system_tuning",
    "core.social_send",
    "core.tool_outcome",
    "core.watchers_file_privacy",
    "core.desktop.uia_discover",
    "core.desktop.monitors",
    "core.secrets_store",
    "core.skills_desktop_tiling",
    "core.skills_display_settings",
    "core.skills_files2_pdf_files",
    "core.skills_network_display_input",
    "core.skills_plus_devices",
    "core.desktop.control_window",
    "core.desktop.hotkeys",
    "core.desktop.uia_base",
]

# Import hook that simulates a real Mac: every win32-family top-level
# import fails exactly as it does on darwin. It MUST raise
# ModuleNotFoundError, not plain ImportError — CPython's own stdlib
# (subprocess.py) catches ModuleNotFoundError specifically around its
# optional ``import msvcrt``, so a plain ImportError would break stdlib
# imports and give a false failure.
_BLOCKER_PRELUDE = textwrap.dedent(
    """
    import sys
    _BLOCKED = ("win32", "pythoncom", "winreg", "pywinauto", "pycaw",
                "comtypes", "_winapi", "win32ctypes", "msvcrt", "winsound")
    class _Win32Blocker:
        def find_spec(self, fullname, path=None, target=None):
            _top = fullname.split(".")[0]
            if _top in _BLOCKED or _top.startswith("win32"):
                raise ModuleNotFoundError(
                    "blocked for Mac Phase 1 test: " + fullname,
                    name=fullname)
            return None
    sys.meta_path.insert(0, _Win32Blocker())
    """
)


def _run_python(code, extra_env=None, timeout=300):
    """Run ``code`` in a fresh interpreter rooted at the worktree."""
    env = dict(os.environ)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


class TestMainImportDarwin(unittest.TestCase):
    def test_import_main_with_darwin_backend_and_win32_blocked(self):
        """(i) ``import main`` succeeds with VYUK_PLATFORM=darwin even
        when every win32-family module is made unimportable."""
        code = _BLOCKER_PRELUDE + (
            "import main\nprint('IMPORT OK')\n"
        )
        proc = _run_python(code, extra_env={"VYUK_PLATFORM": "darwin"})
        self.assertEqual(
            proc.returncode, 0,
            "import main failed with win32 blocked:\n" + proc.stderr[-3000:],
        )
        self.assertIn("IMPORT OK", proc.stdout)


class TestBackendDarwin(unittest.TestCase):
    def test_get_backend_is_darwin(self):
        """(ii) VYUK_PLATFORM=darwin selects the MacBackend."""
        from core.platform import get_backend, reset_backend_cache

        with mock.patch.dict(os.environ, {"VYUK_PLATFORM": "darwin"}):
            try:
                reset_backend_cache()
                self.assertEqual(get_backend().name, "darwin")
            finally:
                reset_backend_cache()


class TestFixedModulesImportBlocked(unittest.TestCase):
    def test_each_fixed_module_imports_with_win32_blocked(self):
        """(iii) Each file fixed in this phase still imports when
        every win32-family module is unimportable."""
        for module in FIXED_MODULES:
            with self.subTest(module=module):
                code = _BLOCKER_PRELUDE + (
                    f"import {module}\nprint('OK', {module!r})\n"
                )
                proc = _run_python(
                    code, extra_env={"VYUK_PLATFORM": "darwin"}
                )
                self.assertEqual(
                    proc.returncode, 0,
                    f"{module} failed to import with win32 blocked:\n"
                    + proc.stderr[-3000:],
                )
                self.assertIn("OK", proc.stdout)


class TestWin32ModulesImportBlocked(unittest.TestCase):
    def test_all_win32_mentioning_modules_import_with_win32_blocked(self):
        """Every module in the ``import main`` closure that touches a
        win32-family module imports with those modules blocked."""
        imports = "\n".join(f"import {m}" for m in WIN32_MODULES)
        code = _BLOCKER_PRELUDE + imports + "\nprint('OK ALL')\n"
        proc = _run_python(code, extra_env={"VYUK_PLATFORM": "darwin"})
        self.assertEqual(
            proc.returncode, 0,
            "a win32-touching module failed to import:\n"
            + proc.stderr[-3000:],
        )
        self.assertIn("OK ALL", proc.stdout)


class TestHonestRefusals(unittest.TestCase):
    """(iv) Previously-bare win32 call paths refuse honestly instead of
    raising ModuleNotFoundError / AttributeError."""

    def test_uia_window_helpers_refuse_honestly(self):
        from core.desktop import control_plus_helpers, uia_base

        for module in (control_plus_helpers, uia_base):
            with self.subTest(module=module.__name__):
                with self.assertRaises(RuntimeError) as ctx:
                    module._uia_window("Notepad")
                self.assertIn("only available on Windows", str(ctx.exception))

    def test_user32_helpers_refuse_honestly(self):
        from core import skills_display_settings, skills_hands3_window_manip

        for module in (skills_display_settings, skills_hands3_window_manip):
            with self.subTest(module=module.__name__):
                with self.assertRaises(RuntimeError) as ctx:
                    module._user32()
                self.assertIn("only available on Windows", str(ctx.exception))

    def test_enum_windows_refuses_honestly_when_backend_seam_fails(self):
        """The legacy _enum_windows body (reached only if the platform
        backend seam fails) refuses honestly instead of AttributeError
        on ctypes.windll."""
        from core.desktop import control_window

        with mock.patch.object(
            control_window, "_routed_backend", return_value=None
        ):
            with self.assertRaises(RuntimeError) as ctx:
                control_window._enum_windows()
            self.assertIn("Windows display APIs", str(ctx.exception))

    def test_darwin_routed_enum_windows_never_raises_import_error(self):
        """With the darwin backend serving, window listing goes to the
        MacBackend, which refuses honestly — no ModuleNotFoundError or
        AttributeError escapes."""
        from core.desktop import control_window
        from core.platform import reset_backend_cache

        with mock.patch.dict(os.environ, {"VYUK_PLATFORM": "darwin"}):
            try:
                reset_backend_cache()
                try:
                    result = control_window._enum_windows()
                except RuntimeError as exc:
                    self.assertIn(
                        "macOS", str(exc),
                        "darwin refusal should name macOS: %s" % exc,
                    )
                else:
                    self.assertIsInstance(result, list)
            finally:
                reset_backend_cache()

    def test_public_entries_refuse_honestly(self):
        """The public tool entries around the hardened paths answer
        with honest Windows-only sentences on a non-Windows host."""
        from core.desktop import control_plus
        from core.desktop.control_plus_volume_network import set_volume_level
        from core.desktop.uia_discover import describe_point
        from core.desktop.volume_control import engine_available
        from core.presence import autostart_enabled
        from core.skills_desktop_prefs import toggle_dark_mode, virtual_desktop
        from core.skills_plus_devices import monitor_control
        from core.skills_system_apps_startup import list_startup_programs
        from core.skills_system_env_disk import registry_read
        from core.skills_system_tuning import mic_control

        self.assertIn(
            "only available on Windows",
            control_plus.get_window_controls("Notepad"),
        )
        self.assertIn(
            "not Windows", set_volume_level(50)
        )
        self.assertIn("not Windows", list_startup_programs())
        self.assertIn("not Windows", toggle_dark_mode("dark"))
        self.assertIn("not Windows", virtual_desktop("status"))
        self.assertIn("not Windows", mic_control("status"))
        self.assertIn("not Windows", monitor_control("list"))
        self.assertIn(
            "not Windows",
            registry_read("HKCU\\Software\\Microsoft\\Windows\\CurrentVersion"),
        )
        self.assertFalse(engine_available())
        self.assertIsNone(describe_point(100, 100))
        self.assertIsNone(autostart_enabled())

    def test_secrets_store_never_selects_dpapi_off_windows(self):
        """DPAPI (ctypes.windll.crypt32) is excluded from the secret
        backend candidates when not on Windows."""
        from core import secrets_store

        self.assertNotIn(
            secrets_store.BACKEND_DPAPI, secrets_store._candidate_backends()
        )
        self.assertNotEqual(
            secrets_store.active_backend_name(), secrets_store.BACKEND_DPAPI
        )


if __name__ == "__main__":
    unittest.main()
