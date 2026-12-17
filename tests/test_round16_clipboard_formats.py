import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.desktop import desktop_clipboard as dc


def _utf16(text):
    return text.encode("utf-16-le") + b"\x00\x00"


class FormatRoundTripTests(unittest.TestCase):
    def tearDown(self):
        dc.set_clipboard_backend(None)

    def test_html_rtf_image_files_round_trip_exact(self):
        formats = {
            13: _utf16("plain"),
            1: b"plain\x00",
            8: b"\x28\x00\x00\x00dib-bytes",
            15: b"dropfiles-bytes",
            49321: b"Version:0.9\r\n<html><b>plain</b></html>",
            49322: b"{\\rtf1 plain}",
            49323: b"\x89PNG\r\n\x1a\npng-bytes",
        }
        backend = {
            "formats": dict(formats),
            "format_names": {
                49321: "HTML Format",
                49322: "Rich Text Format",
                49323: "PNG",
            },
        }
        dc.set_clipboard_backend(backend)
        self.assertEqual(
            dc.clipboard_format_kinds(),
            {"text", "image", "files", "html", "rtf"})
        pasted, note = dc.clipboard_paste("replacement", lambda: None)
        self.assertTrue(pasted)
        self.assertIn("history-excluded", note)
        self.assertEqual(backend["formats"], formats)

    def test_invalid_backend_formats_skipped_counted(self):
        dc.set_clipboard_backend({"formats": {
            13: _utf16("ok"), -1: b"x", True: b"y", 8: "not-bytes"}})
        snap = dc.save_clipboard()
        self.assertEqual(list(snap.formats), [13])
        self.assertEqual(snap.skipped, 3)

    def test_huge_text_probe_and_prefix_bounded(self):
        dc.set_clipboard_backend(
            {"formats": {13: _utf16("x" * 300000)}})
        self.assertEqual(dc.clipboard_text_chars(), 300000)
        self.assertEqual(len(dc.read_clipboard_text_prefix(2000)), 2000)

    def test_read_clipboard_huge_and_kinds(self):
        from core.funnel.tools_handlers_data_services import (
            ToolHandlersDataServicesMixin as M)

        dc.set_clipboard_backend(
            {"formats": {13: _utf16("word " * 20000)}})
        out = M._tool_read_clipboard(object())
        self.assertIn("100,000 chars", out)
        self.assertLess(len(out), 1200)
        dc.set_clipboard_backend({"formats": {8: b"dib"}})
        self.assertIn("image", M._tool_read_clipboard(object()))
        dc.set_clipboard_backend({
            "formats": {49321: b"<b>x</b>"},
            "format_names": {49321: "HTML Format"}})
        self.assertIn("HTML", M._tool_read_clipboard(object()))
        dc.set_clipboard_backend({"formats": {15: b"x"}})
        self.assertIn("files", M._tool_read_clipboard(object()))
        dc.set_clipboard_backend({"formats": {}})
        self.assertIn("empty", M._tool_read_clipboard(object()))


class WritePasteSecretTests(unittest.TestCase):
    def tearDown(self):
        dc.set_clipboard_backend(None)

    def test_write_empty_leaves_clipboard(self):
        from core.desktop import control_system as cs

        store = {"text": "OLD"}
        fake = types.SimpleNamespace(
            copy=lambda t: store.__setitem__("text", t),
            paste=lambda: store["text"])
        with mock.patch.dict(sys.modules, {"pyperclip": fake}):
            out = cs.write_clipboard("")
        self.assertIn("Nothing to copy", out)
        self.assertEqual(store["text"], "OLD")

    def test_write_pasteback_failure_not_claimed_confirmed(self):
        from core.desktop import control_system as cs

        def boom():
            raise RuntimeError("locked by another app")

        fake = types.SimpleNamespace(copy=lambda t: None, paste=boom)
        with mock.patch.dict(sys.modules, {"pyperclip": fake}):
            out = cs.write_clipboard("hello world")
        self.assertIn("could not be read back", out)

    def test_write_secret_excluded_from_history(self):
        from core.desktop import control_system as cs

        backend = {"formats": {13: _utf16("old")}}
        dc.set_clipboard_backend(backend)
        out = cs.write_clipboard("my password is hunter2secret")
        self.assertTrue(backend["history_excluded"])
        self.assertIn("kept out of clipboard history", out)
        self.assertNotIn("hunter2secret", out)

    def test_paste_text_secret_preview_hidden_and_excluded(self):
        from core import skills_network_display_input as ndi
        from core.desktop import control as hub

        backend = {"formats": {}}
        dc.set_clipboard_backend(backend)
        with mock.patch.object(
                hub, "press_hotkey",
                return_value="Pressed hotkey: ctrl+v"), \
                mock.patch(
                    "core.input_guard.typing_blocked_reason",
                    return_value=None):
            out = str(ndi.paste_text(
                "my password is hunter2secret please"))
        self.assertNotIn("hunter2secret", out)
        self.assertIn("preview hidden", out)
        self.assertTrue(backend["history_excluded"])

    def test_paste_text_race_refuses_wrong_content(self):
        from core import skills_network_display_input as ndi
        from core.desktop import control as hub

        store = {"text": ""}
        fake = types.SimpleNamespace(
            copy=lambda t: store.__setitem__("text", "OTHER APP"),
            paste=lambda: store["text"])
        with mock.patch.dict(sys.modules, {"pyperclip": fake}), \
                mock.patch.object(hub, "press_hotkey") as hotkey, \
                mock.patch(
                    "core.input_guard.typing_blocked_reason",
                    return_value=None):
            out = ndi.paste_text("hello world")
        self.assertIn("did not happen", out)
        hotkey.assert_not_called()

    def test_generated_password_excluded_and_flag_failure_clears(self):
        from core import skills_smart

        backend = {"formats": {}}
        dc.set_clipboard_backend(backend)
        out = skills_smart.generate_password(16)
        self.assertIn("put it on your clipboard", out)
        self.assertTrue(backend["history_excluded"])
        with mock.patch.object(
                dc, "_set_text_excluding_history",
                return_value=(True, False)):
            self.assertFalse(skills_smart._write_clipboard("secret"))
        self.assertEqual(backend["formats"], {})


class AppendAndVerifyTests(unittest.TestCase):
    def tearDown(self):
        dc.set_clipboard_backend(None)

    def test_append_huge_refused_before_load(self):
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)

        dc.set_clipboard_backend(
            {"formats": {13: _utf16("x" * 999999)}})
        fake = types.SimpleNamespace(
            paste=mock.Mock(side_effect=AssertionError("loaded")),
            copy=mock.Mock())
        with mock.patch.dict(sys.modules, {"pyperclip": fake}):
            out = write_clipboard_core("more text", append=True)
        self.assertIn("Nothing was appended", out)
        fake.paste.assert_not_called()

    def test_append_race_refuses_overwrite(self):
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)

        reads = iter(["first", "changed by other app"])
        fake = types.SimpleNamespace(
            paste=lambda: next(reads), copy=mock.Mock())
        with mock.patch.dict(sys.modules, {"pyperclip": fake}):
            out = write_clipboard_core("added", append=True)
        self.assertIn("another app changed", out)
        fake.copy.assert_not_called()

    def test_append_secret_combined_excluded(self):
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)

        backend = {"formats": {13: _utf16("note")}}
        dc.set_clipboard_backend(backend)
        fake = types.SimpleNamespace(
            paste=lambda: "note", copy=mock.Mock())
        with mock.patch.dict(sys.modules, {"pyperclip": fake}):
            out = write_clipboard_core(
                "my password is hunter2secret", append=True)
        self.assertTrue(backend["history_excluded"])
        self.assertNotIn("hunter2secret", str(out))
        fake.copy.assert_not_called()

    def test_clipboard_equals_huge_mismatch_without_load(self):
        from core import tool_outcome

        dc.set_clipboard_backend(
            {"formats": {13: _utf16("x" * 500000)}})
        ok, evidence = tool_outcome.clipboard_equals("short")
        self.assertFalse(ok)
        self.assertIn("500000", evidence)


class FileDropTests(unittest.TestCase):
    def test_dropfiles_nul_refused(self):
        from core.skills_files2_pdf_files import _dropfiles_blob

        with self.assertRaises(ValueError):
            _dropfiles_blob(["C:\\ok.txt\x00C:\\evil.exe"])
        with self.assertRaises(ValueError):
            _dropfiles_blob([""])

    def test_copy_protected_file_refused(self):
        from core.skills_files2_pdf_files import copy_file_to_clipboard

        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "credentials.json"
            target.write_text("{}")
            out = copy_file_to_clipboard(str(target))
        self.assertIn("protected", out)
        self.assertIn("will not put it on the clipboard", out)

    def test_protected_gate_map_covers_copy_file(self):
        from core.funnel.tools_gate_paths import _FILE_READ_PATH_ARGS

        self.assertEqual(
            _FILE_READ_PATH_ARGS["copy_file_to_clipboard"], ("path",))

    def test_summarise_paths_escapes_control_chars(self):
        from core.skills_desktop_tiling import _summarise_paths

        out = _summarise_paths(["C:\\a.txt\nsecond line\x07"])
        self.assertNotIn("\nsecond", out)
        self.assertIn("\\u000a", out)


class MonitorAndTypeTests(unittest.TestCase):
    def tearDown(self):
        dc.set_clipboard_backend(None)

    def test_monitor_skips_reloading_same_huge_clipboard(self):
        from core.desktop import clipboard_monitor as cm

        dc.set_clipboard_backend(
            {"formats": {13: _utf16("x" * 2000000)}})
        monitor = cm.ClipboardMonitor()
        monitor._last_huge_chars = 2000000
        monitor._running = True
        fake = mock.MagicMock()
        fake.paste.side_effect = AssertionError("reloaded huge text")
        with mock.patch.dict(sys.modules, {"pyperclip": fake}), \
                mock.patch.object(
                    cm.time, "sleep", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                monitor._watch_loop()
        fake.paste.assert_not_called()

    def test_type_clipboard_image_named(self):
        from core.skills_hands3_capture_scroll import type_clipboard

        dc.set_clipboard_backend({"formats": {8: b"dib"}})
        with mock.patch(
                "core.skills_hands3_capture_scroll._input_blocked",
                return_value=None):
            out = type_clipboard()
        self.assertIn("image", out)

    def test_clear_discloses_history_remains(self):
        from core import skills_desktop_prefs as prefs

        user32 = mock.MagicMock()
        user32.OpenClipboard.return_value = True
        user32.EmptyClipboard.return_value = True
        user32.CountClipboardFormats.return_value = 0
        with mock.patch.object(prefs, "_is_windows", return_value=True), \
                mock.patch("ctypes.windll", create=True) as windll:
            windll.user32 = user32
            out = prefs.clear_clipboard()
        self.assertIn("history", str(out))
        self.assertIn("not removed", str(out))


if __name__ == "__main__":
    unittest.main()
