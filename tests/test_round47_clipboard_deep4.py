import sys
import types
import unittest
from unittest import mock

from core.desktop import clipboard_monitor as cm
from core.desktop import desktop_clipboard as dc


def _blob(text):
    return text.encode("utf-16-le") + b"\x00\x00"


class ClipboardDeep4Tests(unittest.TestCase):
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

    def test_restore_keeps_nontext_copy_during_paste(self):
        def paste_and_copy_image():
            self.backend["formats"] = {8: b"image-bytes"}
            return True

        ok, note = dc.clipboard_paste("hello", paste_and_copy_image)
        self.assertTrue(ok)
        self.assertIn("changed while pasting", note)
        self.assertEqual(self.backend["formats"], {8: b"image-bytes"})

    def test_restore_keeps_same_text_extra_format_during_paste(self):
        def paste_and_copy_html():
            self.backend["formats"] = {
                13: _blob("hello"), 49383: b"<b>hello</b>"}
            self.backend["format_names"] = {49383: "HTML Format"}
            return True

        ok, note = dc.clipboard_paste("hello", paste_and_copy_html)
        self.assertTrue(ok)
        self.assertIn("changed while pasting", note)
        self.assertIn(49383, self.backend["formats"])

    def test_place_failure_keeps_previous_and_names_it(self):
        class Bad(dict):
            def __setitem__(self, key, value):
                if key == "formats" and value \
                        and value.get(13) == _blob("hello"):
                    raise RuntimeError("locked")
                super().__setitem__(key, value)

        backend = Bad(formats={13: _blob("previous copy here")})
        dc.set_clipboard_backend(backend)
        ok, note = dc.clipboard_paste("hello", lambda: True)
        self.assertFalse(ok)
        self.assertIn("previous clipboard is unchanged", note)
        self.assertEqual(
            dc.read_clipboard_text_prefix(30), "previous copy here")

    def test_drag_refuses_when_clipboard_cannot_be_saved(self):
        class BadGet(dict):
            def get(self, key, default=None):
                raise RuntimeError("locked")

        dc.set_clipboard_backend(BadGet())
        result = dc.ole_drag_drop(0, 0, 10, 10)
        self.assertIn("Drag refused", result)
        self.assertIn("could not be saved", result)

    def test_drag_coordinate_and_duration_shapes(self):
        for args in ((True, 0, 10, 10), ("5", 0, 10, 10),
                     (0, 0, 10.5, 10), (0, 0, float("inf"), 10)):
            result = dc.ole_drag_drop(*args)
            self.assertIn("Drag refused", result, args)
        result = dc.ole_drag_drop(0, 0, 10, 10, duration=float("nan"))
        self.assertIn("Drag refused", result)
        result = dc.ole_drag_drop(0, 0, 10, 10, duration="fast")
        self.assertIn("Drag refused", result)

    def test_drag_unreadable_after_keeps_current(self):
        import core.desktop.cursor as cursor

        calls = {"n": 0}
        real_save = dc.save_clipboard

        def flaky_save():
            calls["n"] += 1
            if calls["n"] == 1:
                return real_save()
            return None

        with mock.patch.object(
                cursor, "drag_cursor", lambda *a, **k: "Dragged."), \
                mock.patch.object(dc, "save_clipboard", flaky_save):
            result = dc.ole_drag_drop(0, 0, 10, 10)
        self.assertIn("could not be read after the drag", result)
        self.assertEqual(
            dc.read_clipboard_text_prefix(20), "old copy")

    def test_append_preserves_history_exclusion(self):
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)

        dc.set_clipboard_backend(None)
        self.store["text"] = "grandma maiden name xyzzy plugh"
        cm.set_history_probe(lambda: True)
        result = str(write_clipboard_core("hello world", append=True))
        self.assertIn("history", result)
        self.assertTrue(
            "exclusion is not available" in result
            or "kept out of clipboard history" in result)

    def test_append_reread_failure_refuses(self):
        from core.funnel.tools_handlers_command_url import (
            write_clipboard_core)

        dc.set_clipboard_backend(None)
        self.store["text"] = "current text"
        calls = {"n": 0}

        def flaky_paste():
            calls["n"] += 1
            if calls["n"] == 1:
                return self.store["text"]
            raise RuntimeError("busy")

        self.fake.paste = flaky_paste
        result = str(write_clipboard_core("more", append=True))
        self.assertIn("could not be re-read", result)
        self.assertEqual(self.store["text"], "current text")

    def test_paste_guard_failure_fails_closed(self):
        import core.input_guard as ig
        from core.skills_network_display_input import paste_text

        with mock.patch.object(
                ig, "typing_blocked_reason",
                side_effect=RuntimeError("guard broke")):
            result = str(paste_text("hello there"))
        self.assertIn("password-field check could not run", result)
        self.assertEqual(self.store["text"], "")

    def test_paste_readback_failure_does_not_press(self):
        from core.skills_network_display_input import paste_text

        self.fake.paste = mock.Mock(side_effect=RuntimeError("busy"))
        result = str(paste_text("hello there"))
        self.assertIn("could not be read back", result)
        self.assertIn("press Ctrl+V yourself", result)

    def test_preview_bidi_and_surrogate_refusal(self):
        from core.desktop.control_system import write_clipboard

        result = write_clipboard("safe\u202eevil text here")
        self.assertNotIn("\u202e", result)
        result = write_clipboard("a\ud800b")
        self.assertIn("Nothing to copy", result)
        from core.skills_network_display_input import paste_text

        result = str(paste_text("a\ud800b"))
        self.assertIn("Nothing to paste", result)

    def test_place_cap_and_surrogate(self):
        self.assertEqual(
            dc.place_text_excluding_history("x" * 1000001),
            (False, False))
        self.assertEqual(
            dc.place_text_excluding_history("a\ud800b"),
            (False, False))
        self.assertEqual(
            dc.read_clipboard_text_prefix(20), "old copy")

    def test_snapshot_alias_clear_and_restore_junk(self):
        blob = bytearray(b"abc")
        snap = dc.ClipboardSnapshot(
            {13: blob, -1: b"x", 2: b"handle", 15: "junk"},
            skipped=-3, format_names={13: "x", "bad": 1},
            history_excluded="false")
        blob[0] = ord("z")
        self.assertEqual(snap.formats, {13: b"abc"})
        self.assertEqual(snap.skipped, 0)
        self.assertIsNone(snap.history_excluded)
        snap.formats[15] = "junk"
        self.assertFalse(dc._restore_snapshot(snap))
        self.assertEqual(self.backend["formats"], {13: b"abc"})
        snap.clear()
        self.assertIsNone(snap.format_names)
        self.assertIsNone(snap.history_excluded)

    def test_monitor_start_failure_and_callback_shape(self):
        monitor = cm.ClipboardMonitor()

        class BadThread:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                raise RuntimeError("no thread")

        with mock.patch.object(cm.threading, "Thread", BadThread):
            self.assertFalse(monitor.start())
        self.assertFalse(monitor._running)
        self.assertTrue(monitor.start())
        monitor.stop()

    def test_clear_unreadable_after_is_unverified(self):
        from core import tool_outcome
        from core.skills_desktop_prefs import clear_clipboard

        with mock.patch(
                "core.desktop.desktop_clipboard."
                "clipboard_format_kinds", return_value=None):
            result = clear_clipboard()
        self.assertTrue(tool_outcome.is_outcome(result))
        self.assertEqual(result.kind, "unverified")
        self.assertEqual(self.backend["formats"], {})

    def test_format_kinds_bound_and_metafile(self):
        self.backend["formats"] = {14: b"meta"}
        self.assertEqual(dc.clipboard_format_kinds(), {"image"})
        self.backend["formats"] = {
            1000 + i: b"x" for i in range(600)}
        kinds = dc.clipboard_format_kinds()
        self.assertIn("other", kinds)


if __name__ == "__main__":
    unittest.main()
