import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from core import tool_outcome
from core.desktop import desktop_clipboard as dc
from core.desktop.clipboard_monitor import clipboard_notice
from core.funnel.tools_handlers_frame_launch import (
    _clipboard_secret_shown)
from core.skills_desktop_tiling import _summarise_paths


class ClipboardDeep2Tests(unittest.TestCase):
    def setUp(self):
        self.backend = {"formats": {}}
        dc.set_clipboard_backend(self.backend)
        self.fake = types.ModuleType("pyperclip")
        self.store = {"text": ""}
        self.fake.copy = lambda t: self.store.__setitem__("text", t)
        self.fake.paste = lambda: self.store["text"]
        self.old = sys.modules.get("pyperclip")
        sys.modules["pyperclip"] = self.fake

    def tearDown(self):
        dc.set_clipboard_backend(None)
        if self.old is None:
            sys.modules.pop("pyperclip", None)
        else:
            sys.modules["pyperclip"] = self.old

    def test_astral_chars_count_and_verify(self):
        text = "hi \U0001F600\U0001F600"
        self.assertEqual(dc.place_text_excluding_history(text),
                         (True, True))
        self.assertEqual(dc.clipboard_text_chars(), 5)
        self.assertEqual(dc.read_clipboard_text_prefix(5), text)
        self.assertEqual(dc.read_clipboard_text_prefix(4),
                         "hi \U0001F600")
        ok, _evidence = tool_outcome.clipboard_equals(text)
        self.assertTrue(ok)

    def test_embedded_nul_and_odd_blob(self):
        self.backend["formats"] = {
            13: "ab\x00cdef".encode("utf-16-le") + b"\x00\x00"}
        self.assertEqual(dc.clipboard_text_chars(), 2)
        self.assertEqual(dc.read_clipboard_text_prefix(100), "ab")
        self.backend["formats"] = {13: b"A"}
        self.assertEqual(dc.clipboard_text_chars(), 0)
        self.assertEqual(dc.read_clipboard_text_prefix(10), "")

    def test_prefix_cap_shapes(self):
        dc.place_text_excluding_history("hello")
        for cap in (float("inf"), float("nan"), True, 2.9, "5",
                    None, -1):
            self.assertIsNone(dc.read_clipboard_text_prefix(cap))
        self.assertEqual(dc.read_clipboard_text_prefix(0), "")

    def test_secret_beyond_400_write_excluded(self):
        from core.desktop.control_system import write_clipboard

        text = "word " * 120 + "sk-" + "A1" * 20
        result = write_clipboard(text)
        self.assertIn("kept out of clipboard history", result)
        self.assertTrue(self.backend["history_excluded"])
        self.assertNotIn("sk-", result)

    def test_secret_beyond_400_paste_excluded(self):
        import core.desktop.control as control
        from core.skills_network_display_input import paste_text

        text = "word " * 120 + "sk-" + "C3" * 20
        with mock.patch.object(control, "press_hotkey",
                               return_value="Pressed"):
            result = str(paste_text(text))
        self.assertIn("kept out of clipboard history", result)
        self.assertTrue(self.backend["history_excluded"])

    def test_secret_beyond_400_append_excluded(self):
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)

        current = "current text"
        self.store["text"] = current
        self.backend["formats"] = {
            13: current.encode("utf-16-le") + b"\x00\x00"}
        result = str(write_clipboard_core(
            "word " * 120 + "sk-" + "B2" * 20, append=True))
        self.assertIn("kept out of clipboard history", result)
        self.assertTrue(self.backend["history_excluded"])

    def test_write_and_paste_shapes(self):
        from core.desktop.control_system import write_clipboard
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)
        from core.skills_network_display_input import paste_text

        self.assertIn("must be given as text", write_clipboard(12345))
        self.assertIn("Nothing to paste", paste_text(12345))
        self.assertIn("Nothing to paste", paste_text(None))
        result = write_clipboard("x", exclude_history="false")
        self.assertNotIn("kept out", result)
        self.store["text"] = "old"
        result = str(write_clipboard_core("new", append="false"))
        self.assertIn("Copied 3", result)
        self.assertEqual(self.store["text"], "new")

    def test_secret_shown_long_padded_digit(self):
        self.assertIsNotNone(_clipboard_secret_shown(
            "sk-" + "a" * 300))
        self.assertIsNotNone(_clipboard_secret_shown(
            "  aB3dEf7hIjKlMnOp  "))
        self.assertIsNotNone(_clipboard_secret_shown(
            "1234567890123456"))
        self.assertIsNone(_clipboard_secret_shown("hello world"))
        self.assertIsNone(_clipboard_secret_shown(12345))

    def test_read_large_single_token_masked(self):
        from core.funnel.tools_handlers_data_services import (
            ToolHandlersDataServicesMixin)

        token = "sk-" + "a" * 3000
        self.backend["formats"] = {
            13: token.encode("utf-16-le") + b"\x00\x00"}
        handler = ToolHandlersDataServicesMixin.__new__(
            ToolHandlersDataServicesMixin)
        result = handler._tool_read_clipboard()
        self.assertIn("masked", result)
        self.assertNotIn("sk-aaaa", result)

    def test_format_kinds_shapes_and_missing_kinds(self):
        self.backend = {"formats": {6: b"x"}}
        dc.set_clipboard_backend(self.backend)
        self.assertEqual(dc.clipboard_format_kinds(), {"image"})
        self.backend = {"formats": {999: b"x"},
                        "format_names": {999: "FileGroupDescriptorW"}}
        dc.set_clipboard_backend(self.backend)
        self.assertEqual(dc.clipboard_format_kinds(), {"files"})
        self.backend = {"formats": {13: b"x"},
                        "format_names": ["broken"]}
        dc.set_clipboard_backend(self.backend)
        self.assertEqual(dc.clipboard_format_kinds(), {"text"})
        self.backend = {"formats": {True: b"x", "13": b"y"}}
        dc.set_clipboard_backend(self.backend)
        self.assertEqual(dc.clipboard_format_kinds(), {"other"})

    def test_backend_state_restore_and_clear(self):
        self.backend = {
            "formats": {13: "old".encode("utf-16-le") + b"\x00\x00"},
            "format_names": {999: "PNG"},
            "history_excluded": False}
        dc.set_clipboard_backend(self.backend)
        pasted, _note = dc.clipboard_paste("new", lambda: None)
        self.assertTrue(pasted)
        self.assertEqual(self.backend["format_names"], {999: "PNG"})
        self.assertFalse(self.backend["history_excluded"])
        self.assertTrue(dc.clear_clipboard_formats())
        self.assertNotIn("format_names", self.backend)
        self.assertNotIn("history_excluded", self.backend)

    def test_handle_formats_skipped_in_snapshot(self):
        self.backend = {"formats": {2: b"bitmap", 14: b"meta",
                                    13: b"a\x00\x00\x00"}}
        dc.set_clipboard_backend(self.backend)
        snap = dc.save_clipboard()
        self.assertEqual(set(snap.formats), {13})
        self.assertEqual(snap.skipped, 2)

    def test_clipboard_paste_honesty(self):
        self.backend = {"formats": {13: b"o\x00\x00\x00"}}
        dc.set_clipboard_backend(self.backend)
        self.assertFalse(dc.clipboard_paste("", lambda: None)[0])
        self.assertFalse(dc.clipboard_paste(None, lambda: None)[0])
        self.assertFalse(dc.clipboard_paste(123, lambda: None)[0])
        self.assertFalse(dc.clipboard_paste("x", None)[0])
        self.assertFalse(dc.clipboard_paste("x", lambda: False)[0])
        self.assertFalse(dc.clipboard_paste(
            "x", lambda: "Could not press")[0])
        self.assertEqual(dc.place_text_excluding_history(None),
                         (False, False))
        self.assertEqual(dc.place_text_excluding_history(123),
                         (False, False))

    def test_summarise_paths_shapes_and_cap(self):
        self.assertIn("holds 0 files", _summarise_paths("abc"))
        out = _summarise_paths(["a.txt", 123, ""], total="9")
        self.assertIn("holds 1 file", out)
        out = _summarise_paths(["x" * 5000])
        self.assertIn("path truncated", out)
        self.assertLess(len(out), 400)
        out = _summarise_paths(["a", "b"], total=1)
        self.assertIn("holds 2 files", out)

    def test_copy_file_symlink_to_protected_refused(self):
        from core.skills_files2_pdf_files import (
            copy_file_to_clipboard)

        with tempfile.TemporaryDirectory() as tmp:
            secret = Path(tmp) / "credentials.json"
            secret.write_text("{}", encoding="utf-8")
            link = Path(tmp) / "innocent.txt"
            try:
                os.symlink(secret, link)
            except OSError:
                self.skipTest("symlinks unavailable")
            result = str(copy_file_to_clipboard(str(link)))
            self.assertIn("protected", result)
            self.assertIn("path", str(copy_file_to_clipboard(12345)))

    def test_monitor_notice_secret_beyond_4096(self):
        text = "word " * 1000 + "sk-" + "A1" * 20
        self.assertIn("content hidden", clipboard_notice(text))
        self.assertNotIn("sk-", clipboard_notice(text))

    def test_contains_secret_shaped_chunked(self):
        from core.distribution_hardening import (
            _contains_secret_shaped)

        self.assertFalse(_contains_secret_shaped("word " * 5000))
        self.assertTrue(_contains_secret_shaped(
            "word " * 5000 + "sk-" + "A1" * 20))
        self.assertFalse(_contains_secret_shaped(12345))


if __name__ == "__main__":
    unittest.main()
