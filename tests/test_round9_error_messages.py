import errno
import json
import pathlib
import re
import unittest

from core.plain_errors import (
    plain_error_text, plain_failure, sanitize_error_text)

ROOT = pathlib.Path(__file__).resolve().parent.parent
RAW_EXC = re.compile(
    r"f[\"'][^\"']*\{(?:e|exc|err|error)\b"
    r"|\bstr\((?:e|exc|err|error)\)"
    r"|type\((?:e|exc|err)\)\.__name__"
    r"|\{(?:e|exc|err|error)!r\}")
GUI_BASELINE = 6
CORE_BASELINE = 1532


def _raw_exc_lines(root):
    total = 0
    for path in sorted((ROOT / root).rglob("*.py")):
        for line in path.read_text(errors="ignore").splitlines():
            if not RAW_EXC.search(line):
                continue
            if ("print(" in line or "_log" in line
                    or "log_" in line or "logger" in line):
                continue
            total += 1
    return total


class PlainErrorTextTests(unittest.TestCase):
    def test_errno_names_file_not_path_or_code(self):
        exc = OSError(errno.ENOENT, "No such file or directory",
                      "/home/someone/private/notes.txt")
        text = plain_error_text(exc)
        self.assertIn("notes.txt", text)
        self.assertIn("try again", text)
        self.assertNotIn("Errno", text)
        self.assertNotIn("/home/someone", text)

    def test_permission_and_disk_full_say_what_to_do(self):
        denied = plain_error_text(
            OSError(errno.EACCES, "Permission denied", "a.txt"))
        self.assertIn("Permission was denied", denied)
        full = plain_error_text(
            OSError(errno.ENOSPC, "No space left", "a.txt"))
        self.assertIn("Free some space", full)

    def test_technical_detail_never_reaches_user(self):
        for exc in (
                ValueError("list index out of range"),
                RuntimeError("'NoneType' object has no attribute 'x'"),
                ValueError("invalid literal for int() with base 10: 'x'"),
                Exception("Traceback (most recent call last): boom"),
                ValueError()):
            text = plain_error_text(exc)
            self.assertIn("Try again", text)
            self.assertNotIn("index", text)
            self.assertNotIn("NoneType", text)
            self.assertNotIn("Traceback", text)
            self.assertNotIn("ValueError", text)

    def test_authored_plain_detail_is_kept(self):
        text = plain_error_text(
            ValueError("Port must be between 1 and 65535"))
        self.assertEqual(
            text, "Port must be between 1 and 65535.")

    def test_missing_detail_and_bad_data_are_plain(self):
        self.assertIn("needed detail was missing",
                      plain_error_text(KeyError("subject")))
        self.assertNotIn("subject", plain_error_text(KeyError("subject")))
        try:
            json.loads("{")
        except json.JSONDecodeError as exc:
            text = plain_error_text(exc)
        self.assertIn("could not be read", text)
        self.assertNotIn("line 1", text)

    def test_missing_part_names_reinstall(self):
        text = plain_error_text(
            ModuleNotFoundError("No module named 'llama_cpp'"))
        self.assertIn("Reinstall VYUK", text)
        self.assertNotIn("llama_cpp", text)

    def test_http_code_becomes_service_trouble(self):
        text = plain_error_text("HTTP 503 from service")
        self.assertIn("having trouble", text)
        self.assertNotIn("503", text)

    def test_url_credentials_and_query_are_stripped(self):
        text = sanitize_error_text(
            "see https://user:pass@example.com/a/b?token=x and/or that")
        self.assertIn("https://example.com/a/b", text)
        self.assertIn("and/or", text)
        self.assertNotIn("pass", text)
        self.assertNotIn("token", text)

    def test_technical_tail_keeps_plain_prefix(self):
        text = sanitize_error_text(
            "Could not convert that: invalid literal for int()")
        self.assertIn("Could not convert that.", text)
        self.assertIn("try again", text)
        self.assertNotIn("invalid literal", text)

    def test_plain_failure_names_action_and_next_step(self):
        text = plain_failure(
            "Export", OSError(errno.EACCES, "denied", "a.txt"))
        self.assertTrue(text.startswith("Export did not work. "))
        self.assertIn("try again", text)


class FunnelAndVoiceTests(unittest.TestCase):
    def test_handler_raise_is_plain(self):
        from core import confirm_gate
        from core.funnel import tools_gate
        from core.funnel.tools_registry import ToolRegistry

        tools_gate.set_session_provenance("user")
        confirm_gate.register_handler(lambda name, summary: True)
        self.addCleanup(confirm_gate.clear_handler)
        self.addCleanup(tools_gate.set_session_provenance, "unknown")
        registry = ToolRegistry()

        def boom():
            raise ValueError("list index out of range")

        registry.register(
            "round9_boom_tool", "Raises.",
            {"type": "object", "properties": {}}, boom)
        result = registry.execute("round9_boom_tool", {})
        message = result.get("message", "")
        self.assertIn("That did not work", message)
        self.assertNotIn("index", message)
        self.assertNotIn("Execution failed", message)

    def test_handler_refusal_string_is_sanitized(self):
        from core import confirm_gate
        from core.funnel import tools_gate
        from core.funnel.tools_registry import ToolRegistry

        tools_gate.set_session_provenance("user")
        confirm_gate.register_handler(lambda name, summary: True)
        self.addCleanup(confirm_gate.clear_handler)
        self.addCleanup(tools_gate.set_session_provenance, "unknown")
        registry = ToolRegistry()
        registry.register(
            "round9_refuse_tool", "Refuses.",
            {"type": "object", "properties": {}},
            lambda: ("Could not read /home/someone/private/notes.txt: "
                     "[Errno 13] Permission denied"))
        result = registry.execute("round9_refuse_tool", {})
        message = result.get("message", "")
        self.assertIn("notes.txt", message)
        self.assertNotIn("Errno", message)
        self.assertNotIn("/home/someone", message)

    def test_spoken_lines_all_say_what_next(self):
        from core.voice.spoken_errors import (
            GENERIC_LINE, spoken_error_text, spoken_line_for_raw_text)

        for kind in ("validation", "unavailable", "refused",
                     "not_confirmed", "timeout", "handler_error",
                     "budget", "mystery"):
            line = spoken_error_text(
                {"status": "failure", "kind": kind,
                 "message": "ValueError: list index out of range"})
            self.assertTrue(line)
            self.assertNotIn("ValueError", line)
            self.assertNotIn("index", line)
        self.assertEqual(
            spoken_line_for_raw_text("Execution failed: boom"),
            GENERIC_LINE)
        self.assertEqual(
            spoken_line_for_raw_text("[Errno 13] denied"),
            GENERIC_LINE)
        self.assertIsNone(
            spoken_line_for_raw_text("Done. File saved."))

    def test_crash_text_has_no_type_or_location(self):
        from core.crash_dialog import crash_dialog_text

        text = crash_dialog_text(
            {"signature": "TypeError at core.foo:bar:12",
             "generated_at": "2026-12-16T00:00:00",
             "unseen_count": 1})
        self.assertIn("internal error", text)
        self.assertIn("send the crash report", text.lower())
        self.assertNotIn("TypeError", text)
        self.assertNotIn("core.foo", text)


class GuardTests(unittest.TestCase):
    def test_gui_raw_exception_baseline_never_grows(self):
        self.assertLessEqual(_raw_exc_lines("gui"), GUI_BASELINE)

    def test_core_raw_exception_baseline_never_grows(self):
        self.assertLessEqual(_raw_exc_lines("core"), CORE_BASELINE)

    def test_main_has_no_raw_exception_message(self):
        text = (ROOT / "main.py").read_text(errors="ignore")
        self.assertNotIn("{exc_type.__name__}: {exc}", text)


if __name__ == "__main__":
    unittest.main()
