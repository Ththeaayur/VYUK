import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


class TestProtectedPathNormalization(unittest.TestCase):
    def test_windows_trailing_dot_and_ads_forms_are_protected(self):
        from core.funnel.tools_gate_paths import _is_protected_path

        for path in (
            r"C:\Users\x\id_rsa.",
            r"C:\Users\x\google_token.json.",
            r"C:\Users\x\.npmrc.",
            r"C:\Users\x\Login Data.",
            r"C:\Users\x\User Data.\Default\Bookmarks",
            r"C:\Users\x\.ssh.\config",
            r"C:\Users\x\.aws.\config",
            r"C:\Users\x\cert.pem.",
            r"C:\Users\x\proj\.env::$DATA",
            r"C:\Users\x\id_rsa::$DATA",
            r"C:\Users\x\.docker.\config.json",
            r"C:\Users\x\.kube.\config",
            r"C:\Users\x\assistant.db.",
            r"C:.ssh\config",
            r"C:.aws\config",
            r"C:\Users\x\prod.env.",
        ):
            self.assertTrue(_is_protected_path(path), path)

    def test_ordinary_paths_stay_unprotected(self):
        from core.funnel.tools_gate_paths import _is_protected_path

        for path in (
            r"C:\Users\x\Documents\notes.txt",
            r"C:\Users\x\project\config.json",
            r"C:\Users\x\project\environment.txt",
        ):
            self.assertFalse(_is_protected_path(path), path)

    def test_install_tree_trailing_dot_folder_is_denied(self):
        from core.funnel.tools_gate_paths import _install_tree_folder

        root = Path(__file__).resolve().parent.parent
        self.assertEqual(
            _install_tree_folder(str(root / "core." / "evil.py")), "core")
        self.assertEqual(
            _install_tree_folder(str(root / "gui " / "evil.py")), "gui")
        self.assertIsNone(
            _install_tree_folder(str(root / "data" / "ok.json")))


class TestExecutablePathNormalization(unittest.TestCase):
    def test_gate_sees_trailing_dot_and_ads_executables(self):
        from core.funnel.tool_classification import _is_executable_path

        for path in (
            r"C:\x\evil.exe.",
            r"C:\x\evil.exe ",
            r"C:\x\evil.exe::$DATA",
            r"C:\x\evil.url",
            r"C:\x\evil.reg",
            r"C:\x\evil.jar",
            r"C:\x\evil.appref-ms",
        ):
            self.assertTrue(_is_executable_path(path), path)
        self.assertFalse(_is_executable_path(r"C:\x\notes.txt"))

    def test_open_path_blocks_trailing_dot_executable(self):
        from core.desktop.control_system import open_path

        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "evil.exe."
            target.write_text("x", encoding="utf-8")
            result = open_path(str(target))
            self.assertIn("Blocked", result)


class TestPresentFileExecutable(unittest.TestCase):
    def test_present_file_refuses_executable(self):
        from core.phase21_tools import present_file_handler

        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "evil.exe."
            target.write_text("x", encoding="utf-8")
            result = present_file_handler(path=str(target))
        self.assertIn("executable", result)


class TestLaunchProtocolRestriction(unittest.TestCase):
    def _handler(self):
        from core.funnel.tools_handlers_capture_launch import (
            ToolHandlersCaptureLaunchMixin,
        )

        return ToolHandlersCaptureLaunchMixin()

    def test_raw_protocol_handler_is_refused(self):
        handler = self._handler()
        for name in ("ms-msdt:/id PCWDiagnostic", "search-ms:query=x",
                     "ms-settings:privacy", "whatsapp:", "file:///etc/passwd"):
            with mock.patch.object(sys, "platform", "win32"), \
                    mock.patch("os.startfile", create=True) as started:
                result = handler._tool_launch_app(name)
            self.assertIn("Refused", result, name)
            started.assert_not_called()

    def test_settings_alias_still_uses_fixed_link(self):
        handler = self._handler()
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch("os.startfile", create=True) as started, \
                mock.patch(
                    "core.funnel.tools_handlers_capture_launch._verify_launch",
                    return_value=True):
            result = handler._tool_launch_app("settings")
        self.assertIn("Opened settings", result)
        started.assert_called_once_with("ms-settings:")

    def test_unknown_browser_name_launches_nothing(self):
        from core.funnel.tools_handlers_frame_launch import _browser_controller

        self.assertIsNone(_browser_controller("python3"))
        self.assertIsNone(_browser_controller("sh"))
        self.assertIsNone(_browser_controller("mshta"))


class TestOpenUrlEncoding(unittest.TestCase):
    def test_spaces_and_quotes_are_encoded_before_open(self):
        from core.funnel.tools_handlers_command_url import (
            ToolHandlersCommandUrlMixin,
        )

        handler = ToolHandlersCommandUrlMixin()
        with mock.patch(
                "core.funnel.tools_handlers_command_url._open_url_attachable",
                return_value=False), \
                mock.patch("webbrowser.open", return_value=True) as opened:
            handler._tool_open_url('https://example.com/a b?q="x"')
        opened.assert_called_once_with(
            "https://example.com/a%20b?q=%22x%22")


class TestRunCommandTrustGaps(unittest.TestCase):
    def test_same_class_bypasses_need_confirm(self):
        from core.desktop.control_shell import _trust_decision

        for command in (
            r"ri C:\x",
            r"rd C:\empty",
            r"rmdir C:\empty",
            "rm /tmp/x",
            r"net.exe user evil Pass1 /add",
            r"sc.exe delete Spooler",
            r"reg.exe delete HKCU\X /f",
            "rm --recursive --force /tmp/x",
            'powershell -Command "del C:\\x"',
            'cmd /c "del x"',
            'bash -c "rm -rf /tmp/x"',
            "iex 'del x'",
            "& ('del') C:\\x",
        ):
            self.assertEqual(
                _trust_decision(command, False)[0], "blocked", command)

    def test_initialize_disk_is_refused(self):
        from core.desktop.control_shell import _trust_decision

        self.assertEqual(
            _trust_decision("Initialize-Disk -Number 0", True)[0],
            "refuse")
        self.assertEqual(
            _trust_decision(r"cipher.exe /w:C:\ ".strip(), True)[0],
            "refuse")

    def test_echo_still_runs(self):
        from core.desktop.control_shell import _trust_decision

        self.assertEqual(_trust_decision("echo del", False)[0], "run")
        self.assertEqual(
            _trust_decision('echo "del x"', False)[0], "run")
        self.assertEqual(
            _trust_decision(
                'powershell -Command "echo del"', False)[0], "run")


class TestSearchProtectedSkip(unittest.TestCase):
    def test_search_skips_protected_files_under_innocent_root(self):
        from core.skills_system2_processes import search_file_contents

        with tempfile.TemporaryDirectory() as td:
            Path(td, "credentials.json").write_text(
                '{"token": "SECRETVALUE123"}\n', encoding="utf-8")
            Path(td, "notes.txt").write_text(
                "hello SECRETVALUE123\n", encoding="utf-8")
            result = search_file_contents("SECRETVALUE123", folder=td)
        self.assertIn("notes.txt", result)
        self.assertNotIn("credentials.json", result)
        self.assertNotIn('"token"', result)


class TestArgvOptionInjection(unittest.TestCase):
    def test_rasdial_name_cannot_be_an_option(self):
        from core.skills_system2_devices import vpn_control

        with mock.patch(
                "core.skills_system2_devices._is_macos",
                return_value=False), \
                mock.patch(
                    "core.skills_system2_devices._is_windows",
                    return_value=True), \
                mock.patch(
                    "core.skills_system2_devices._run") as run:
            result = vpn_control("connect", "/disconnect", confirm=True)
        self.assertIn("doesn't look like", result)
        run.assert_not_called()

    def test_trace_route_target_cannot_be_slash_option(self):
        from core.skills_network_diag import trace_route

        result = trace_route("/h")
        self.assertIn("doesn't look like", result)

    def test_uninstall_interpreter_is_refused(self):
        from core.skills_plus_apps_files import preview_uninstall_target

        result = preview_uninstall_target(sys.executable + " -c pass")
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()
