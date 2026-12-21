import sys
import types
import unittest
from unittest import mock

from core.desktop import clipboard_monitor as cm
from core.desktop import desktop_clipboard as dc


def _blob(text):
    return text.encode("utf-16-le") + b"\x00\x00"


class ClipboardDeep5Tests(unittest.TestCase):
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

    def test_paste_outcome_false_shapes(self):
        for outcome in ("false", "False", {"ok": False}, [],
                        "paste failed", "not pasted",
                        "unable to paste"):
            dc.set_clipboard_backend(
                {"formats": {13: _blob("old copy")}})
            ok, note = dc.clipboard_paste(
                "hello", lambda o=outcome: o)
            self.assertFalse(ok, outcome)
            self.assertIn("did not run", note)
            self.assertEqual(
                dc.read_clipboard_text_prefix(20), "old copy")
        for outcome in (None, True, "Pasted."):
            dc.set_clipboard_backend(
                {"formats": {13: _blob("old copy")}})
            ok, _note = dc.clipboard_paste(
                "hello", lambda o=outcome: o)
            self.assertTrue(ok, outcome)

    def test_drag_preserves_skipped_bitmap(self):
        import core.desktop.cursor as cursor

        backend = {"formats": {2: b"bitmap", 13: _blob("old")}}
        dc.set_clipboard_backend(backend)
        with mock.patch.object(
                cursor, "drag_cursor", lambda *a, **k: "Dragged."):
            result = dc.ole_drag_drop(0, 0, 10, 10)
        self.assertIn("Dragged.", result)
        self.assertEqual(backend["formats"][2], b"bitmap")
        self.assertEqual(
            dc.read_clipboard_text_prefix(10), "old")

    def test_grab_selection_keeps_copy_made_after_grab(self):
        from core import skills_senses_checks as senses
        from core.desktop import control

        def press(_chord):
            self.backend["formats"] = {13: _blob("selected text")}
            return "Pressed."

        self.fake.paste = lambda: "selected text"
        real_prefix = dc.read_clipboard_text_prefix
        calls = {"n": 0}

        def flaky_prefix(cap):
            calls["n"] += 1
            return "user new copy"

        with mock.patch.object(control, "press_hotkey", press), \
                mock.patch.object(
                    dc, "read_clipboard_text_prefix", flaky_prefix):
            text = senses._grab_selection()
        self.assertEqual(text, "selected text")
        self.assertEqual(
            real_prefix(30), "selected text")

    def test_grab_selection_restores_when_unchanged(self):
        from core import skills_senses_checks as senses
        from core.desktop import control

        def press(_chord):
            self.backend["formats"] = {13: _blob("selected text")}
            return "Pressed."

        self.fake.paste = lambda: "selected text"
        with mock.patch.object(control, "press_hotkey", press):
            text = senses._grab_selection()
        self.assertEqual(text, "selected text")
        self.assertEqual(
            dc.read_clipboard_text_prefix(30), "old copy")

    def test_append_reread_nontext_refuses(self):
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)

        dc.set_clipboard_backend(None)
        values = ["old text", None]
        self.fake.paste = lambda: values.pop(0) if values else ""
        copied = []
        self.fake.copy = copied.append
        result = str(write_clipboard_core("new", append=True))
        self.assertIn("Nothing was appended", result)
        self.assertEqual(copied, [])

    def test_append_over_files_refuses(self):
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)

        backend = {"formats": {15: b"files-blob"}}
        dc.set_clipboard_backend(backend)
        self.fake.paste = lambda: ""
        result = str(write_clipboard_core("new text", append=True))
        self.assertIn("Nothing was appended", result)
        self.assertIn("files", result)
        self.assertEqual(backend["formats"], {15: b"files-blob"})

    def test_snapshot_bounds(self):
        snap = dc.ClipboardSnapshot(
            {1000 + i: b"x" * 100 for i in range(2000)},
            format_names={1000 + i: "n" * 5000
                          for i in range(2000)})
        self.assertLessEqual(len(snap.formats), 512)
        self.assertGreaterEqual(snap.skipped, 1488)
        self.assertLessEqual(snap.total_bytes, 16 * 1024 * 1024)
        for name in (snap.format_names or {}).values():
            self.assertLessEqual(len(name), 256)
        dc.set_clipboard_backend({"formats": {
            13: b"x" * (17 * 1024 * 1024), 1: b"hi"}})
        saved = dc.save_clipboard()
        self.assertEqual(list(saved.formats), [1])
        self.assertEqual(saved.skipped, 1)

    def test_secret_prefixes_excluded_and_scrubbed(self):
        from core.desktop.control_system import write_clipboard
        from core.distribution_hardening import _scrub_text

        secret = "rk_test_4eC39HqLyjWDarjt"
        result = write_clipboard(secret)
        self.assertNotIn(secret, result)
        self.assertIn("preview hidden", result)
        self.assertTrue(self.backend.get("history_excluded"))
        for text in ("token glpat-abcdefghijklmnopqrstuv end",
                     "key rk_test_4eC39HqLyjWDarjt end",
                     "key sk_live_4eC39HqLyjWDarjt end"):
            scrubbed = _scrub_text(text)
            self.assertIn("[redacted]", scrubbed, text)
            self.assertNotIn("abcdefghijklmnopqrstuv", scrubbed)
        self.assertIn("content hidden",
                      cm.clipboard_notice(secret))

    def test_read_clipboard_strips_hidden_controls(self):
        from core.funnel.tools_handlers_data_services import (
            ToolHandlersDataServicesMixin)

        handler = ToolHandlersDataServicesMixin.__new__(
            ToolHandlersDataServicesMixin)
        dc.set_clipboard_backend({"formats": {13: _blob(
            "\x1b[31mhello\u202eevil\u202c world\x07 text")}})
        result = handler._tool_read_clipboard()
        self.assertIn("hello", result)
        self.assertNotIn("\u202e", result)
        self.assertNotIn("\x1b", result)
        self.assertNotIn("\x07", result)

    def test_write_error_echo_clean_and_bounded(self):
        from core.desktop.control_system import write_clipboard

        dc.set_clipboard_backend(None)

        def boom(_text):
            raise RuntimeError("\u202eevil\n" + "x" * 5000)

        self.fake.copy = boom
        result = write_clipboard("plain text here")
        self.assertIn("Could not write", result)
        self.assertNotIn("\u202e", result)
        self.assertLess(len(result), 300)


if __name__ == "__main__":
    unittest.main()
