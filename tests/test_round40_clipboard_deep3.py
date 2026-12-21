import sys
import types
import unittest
from unittest import mock

from core import tool_outcome
from core.desktop import clipboard_monitor as cm
from core.desktop import desktop_clipboard as dc
from core.desktop.clipboard_monitor import clipboard_notice


def _blob(text):
    return text.encode("utf-16-le") + b"\x00\x00"


class ClipboardDeep3Tests(unittest.TestCase):
    def setUp(self):
        self.backend = {"formats": {13: _blob("old copy")}}
        dc.set_clipboard_backend(self.backend)
        self.fake = types.ModuleType("pyperclip")
        self.store = {"text": ""}
        self.fake.copy = lambda t: self.store.__setitem__("text", t)
        self.fake.paste = lambda: self.store["text"]
        self.old = sys.modules.get("pyperclip")
        sys.modules["pyperclip"] = self.fake

    def tearDown(self):
        dc.set_clipboard_backend(None)
        cm.set_history_probe(None)
        if self.old is None:
            sys.modules.pop("pyperclip", None)
        else:
            sys.modules["pyperclip"] = self.old

    def test_restore_keeps_copy_made_during_paste(self):
        def paste_and_copy():
            self.backend["formats"] = {13: _blob("new copy")}
            return True

        ok, note = dc.clipboard_paste("hello", paste_and_copy)
        self.assertTrue(ok)
        self.assertIn("changed while pasting", note)
        self.assertEqual(dc.read_clipboard_text_prefix(20), "new copy")

    def test_paste_outcome_shapes(self):
        for outcome in (tool_outcome.failed("no", "x"),
                        "failed to paste", "Error: busy", 0, False):
            self.backend["formats"] = {13: _blob("old copy")}
            ok, note = dc.clipboard_paste(
                "hello", lambda o=outcome: o)
            self.assertFalse(ok, outcome)
            self.assertIn("did not run", note)
        ok, _note = dc.clipboard_paste("hello", lambda: None)
        self.assertTrue(ok)

    def test_drag_restore_keeps_copy_made_during_drag(self):
        import core.desktop.cursor as cursor

        def drag(*args, **kwargs):
            self.backend["formats"] = {13: _blob("drag copy")}
            return "Dragged."

        with mock.patch.object(cursor, "drag_cursor", drag):
            result = dc.ole_drag_drop(0, 0, 10, 10)
        self.assertIn("changed during the drag", result)
        self.assertEqual(dc.read_clipboard_text_prefix(20),
                         "drag copy")

    def test_nul_text_refused_everywhere(self):
        from core.desktop.control_system import write_clipboard
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)
        from core.skills_network_display_input import paste_text

        self.assertEqual(
            dc.place_text_excluding_history("ab\x00cd"),
            (False, False))
        self.assertIn("NUL", write_clipboard("ab\x00cd"))
        self.assertIn("NUL", paste_text("ab\x00cd"))
        self.store["text"] = "current"
        self.assertIn("NUL", str(write_clipboard_core(
            "ab\x00cd", append=True)))
        self.assertEqual(dc.read_clipboard_text_prefix(20),
                         "old copy")
        ok, _evidence = tool_outcome.clipboard_equals(123)
        self.assertFalse(ok)

    def test_detector_failure_fails_closed(self):
        import core.desktop.control as control
        import core.distribution_hardening as dh
        from core.desktop.control_system import write_clipboard
        from core.skills_network_display_input import paste_text

        with mock.patch.object(
                dh, "_scrub_text", side_effect=RuntimeError("boom")):
            result = write_clipboard("marker-value-1234567890")
            self.assertNotIn("marker-value", result)
            self.assertTrue(self.backend["history_excluded"])
            with mock.patch.object(
                    control, "press_hotkey", return_value="Pressed"):
                result = str(paste_text("marker-value-1234567890"))
            self.assertNotIn("marker-value", result)
            self.assertTrue(self.backend["history_excluded"])

    def test_exact_readback_catches_extra_content(self):
        import core.desktop.control as control
        from core.desktop.control_system import write_clipboard
        from core.skills_network_display_input import paste_text

        original = dc.place_text_excluding_history

        def place_then_extend(text):
            result = original(text)
            self.backend["formats"] = {13: _blob(text + " EXTRA")}
            return result

        secret = "sk-" + "B2" * 20
        with mock.patch.object(
                dc, "place_text_excluding_history",
                place_then_extend):
            self.assertIn("did not stick", write_clipboard(secret))
            with mock.patch.object(
                    control, "press_hotkey", return_value="Pressed"):
                self.assertIn("did not happen",
                              str(paste_text(secret)))

    def test_format_kind_name_variants_and_detect_shapes(self):
        from core.skills_desktop_tiling import (
            _detect_clipboard_kind, _summarise_paths)

        self.backend["formats"] = {
            49394: b"x", 49395: b"y", 49396: b"z", 49397: b"w"}
        self.backend["format_names"] = {
            49394: " PNG ", 49395: "HTML Format ",
            49396: "FileNameW ",
            49397: "image/png; charset=binary"}
        self.assertEqual(dc.clipboard_format_kinds(),
                         {"image", "html", "files"})
        self.assertIn("holds 1 file",
                      _summarise_paths(["C:\\a.txt"], total=10 ** 20))

        class FakeUser32:
            def OpenClipboard(self, _hwnd):
                return "false"

            def CloseClipboard(self):
                return True

        self.assertEqual(_detect_clipboard_kind(FakeUser32()),
                         "unavailable")

        class RaisingUser32:
            def OpenClipboard(self, _hwnd):
                raise RuntimeError("boom")

        self.assertEqual(_detect_clipboard_kind(RaisingUser32()),
                         "unavailable")

    def test_monitor_bounds_probe_and_notice(self):
        monitor = cm.ClipboardMonitor(
            min_length=10 ** 9, debounce_seconds=1e9)
        self.assertEqual(monitor.min_length, 60)
        self.assertEqual(monitor.debounce_seconds, 1.5)
        cm.set_history_probe(lambda: "false")
        self.assertIsNone(cm.clipboard_excluded_from_history())
        cm.set_history_probe(lambda: 1)
        self.assertIsNone(cm.clipboard_excluded_from_history())
        cm.set_history_probe(lambda: True)
        self.assertTrue(cm.clipboard_excluded_from_history())
        notice = clipboard_notice(
            "word " * 1200 + "password is hunter2secret")
        self.assertIn("content hidden", notice)

    def test_monitor_excluded_then_unknown_retries(self):
        monitor = cm.ClipboardMonitor(
            min_length=5, debounce_seconds=0.05)
        texts = ["first excluded text", "second ordinary text"]
        probes = [True, None, False]
        seen = []
        monitor.on_new_content = seen.append
        monitor._running = True

        paste_calls = []

        def fake_paste():
            paste_calls.append(1)
            if len(paste_calls) == 1:
                return texts[0]
            if len(paste_calls) <= 3:
                return texts[1]
            monitor._running = False
            return ""

        def fake_probe():
            return probes.pop(0) if probes else False

        self.fake.paste = fake_paste
        with mock.patch.object(
                cm, "clipboard_excluded_from_history", fake_probe), \
                mock.patch.object(cm.time, "sleep", lambda _s: None):
            monitor._watch_loop(monitor._generation)
        self.assertEqual(seen, ["second ordinary text"])
        self.assertFalse(monitor._running)

    def test_monitor_callback_failure_retries_and_digest_full(self):
        monitor = cm.ClipboardMonitor(
            min_length=5, debounce_seconds=0.05)
        calls = []

        def flaky(text):
            calls.append(text)
            if len(calls) == 1:
                raise RuntimeError("boom")
            monitor._running = False

        monitor.on_new_content = flaky
        monitor._running = True
        self.fake.paste = lambda: "ordinary copied text"
        with mock.patch.object(
                cm, "clipboard_excluded_from_history",
                lambda: False), \
                mock.patch.object(cm.time, "sleep", lambda _s: None):
            monitor._watch_loop(monitor._generation)
        self.assertEqual(len(calls), 2)

    def test_dropfiles_shapes_and_bounds(self):
        from core.skills_files2_pdf_files import _dropfiles_blob

        for bad in ("C:\\a.txt", [], ["C:\\a.txt"] * 1001,
                    ["x" * 40000], [123], [""]):
            with self.assertRaises(ValueError):
                _dropfiles_blob(bad)
        self.assertTrue(_dropfiles_blob(["C:\\a.txt"]))

    def test_files_equal_shapes(self):
        self.assertFalse(tool_outcome.clipboard_files_equal(123)[0])
        self.assertFalse(tool_outcome.clipboard_files_equal("")[0])
        with mock.patch.object(
                tool_outcome, "_clipboard_files_xclip",
                return_value=["# comment", "/tmp/a.txt"]):
            ok, _evidence = tool_outcome.clipboard_files_equal(
                "/tmp/a.txt")
        self.assertFalse(ok)

    def test_clear_clipboard_backend_seam(self):
        from core.skills_desktop_prefs import clear_clipboard

        result = clear_clipboard()
        self.assertIn("verified empty", str(result))
        self.assertEqual(self.backend["formats"], {})

    def test_type_clipboard_length_race(self):
        from core.skills_hands3_capture_scroll import type_clipboard

        self.backend["formats"] = {13: _blob("short")}
        with mock.patch.object(
                dc, "clipboard_text_chars", return_value=100):
            result = type_clipboard()
        self.assertIn("changed while it was being read",
                      str(result))


if __name__ == "__main__":
    unittest.main()
