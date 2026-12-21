import json
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

from core import skills_productivity as sp
from core.desktop import clipboard_monitor as cm


class SnippetStoreCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "snippets.json"
        patcher = mock.patch.object(sp, "_store_path",
                                    return_value=self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write_store(self, data):
        self.path.write_text(json.dumps(data), encoding="utf-8")

    def read_store(self):
        return json.loads(self.path.read_text(encoding="utf-8"))


class TestIdentityCollisions(SnippetStoreCase):
    def test_case_variant_duplicates_collapse_to_newest(self):
        self.write_store({
            "Address": {"text": "OLD", "saved_at": "2026-01-01T00:00:00"},
            "address": {"text": "NEW", "saved_at": "2026-06-01T00:00:00"}})
        store, dropped, corrupt = sp._load_store()
        self.assertFalse(corrupt)
        self.assertEqual(list(store), ["address"])
        self.assertEqual(store["address"]["text"], "NEW")
        self.assertEqual(dropped, 1)

    def test_delete_removes_shadow_so_it_cannot_resurrect(self):
        self.write_store({
            "Address": {"text": "OLD", "saved_at": "2026-01-01T00:00:00"},
            "address": {"text": "NEW", "saved_at": "2026-06-01T00:00:00"}})
        self.assertIn("Deleted snippet", sp.delete_snippet("ADDRESS"))
        self.assertEqual(self.read_store(), {})
        self.assertIn("No snippets saved yet", sp.list_snippets())

    def test_save_replaces_every_identity_variant(self):
        self.write_store({
            "Address": {"text": "OLD", "saved_at": "2026-01-01T00:00:00"},
            "address": {"text": "NEW", "saved_at": "2026-06-01T00:00:00"}})
        sp.save_snippet("ADDRESS", "THIRD")
        self.assertEqual(list(self.read_store()), ["ADDRESS"])

    def test_unicode_variants_are_one_snippet(self):
        nfc = unicodedata.normalize("NFC", "café")
        nfd = unicodedata.normalize("NFD", "café")
        sp.save_snippet(nfc, "ONE")
        result = sp.save_snippet(nfd, "TWO")
        self.assertIn("replaced", result)
        self.assertEqual(len(self.read_store()), 1)
        sp.save_snippet("Straße", "A")
        result = sp.save_snippet("STRASSE", "B")
        self.assertIn("replaced", result)
        self.assertEqual(len(self.read_store()), 2)

    def test_padded_stored_name_is_reachable(self):
        self.write_store({
            " address ": {"text": "SPACED", "saved_at": ""}})
        store, dropped, _ = sp._load_store()
        self.assertEqual(list(store), ["address"])
        self.assertEqual(dropped, 0)


class TestNameValidation(SnippetStoreCase):
    def test_control_characters_in_name_refused(self):
        for name in ("evil\nbank", "a\x1b[31mRED", "x\u202ey"):
            result = sp.save_snippet(name, "text")
            self.assertIn("control characters", result)
            self.assertIn("not saved", result)
        self.assertIn("No snippets saved yet", sp.list_snippets())

    def test_stored_control_name_dropped_and_counted(self):
        self.write_store({
            "evil\nbank": {"text": "x", "saved_at": ""},
            "good": {"text": "y", "saved_at": ""}})
        store, dropped, _ = sp._load_store()
        self.assertEqual(list(store), ["good"])
        self.assertEqual(dropped, 1)
        self.assertNotIn("evil", sp.list_snippets())

    def test_non_string_name_and_text_refused(self):
        self.assertIn("must be text", sp.save_snippet(123, "x"))
        self.assertIn("must be text", sp.save_snippet("n", 456))
        self.assertIn("must be text", sp.save_snippet("n", None))
        self.assertIn("No snippets saved yet", sp.list_snippets())


class TestBounds(SnippetStoreCase):
    def test_oversize_stored_entries_dropped(self):
        self.write_store({
            "big": {"text": "z" * 4001, "saved_at": ""},
            "n" * 41: {"text": "q", "saved_at": ""},
            "ok": {"text": "fine", "saved_at": ""}})
        store, dropped, _ = sp._load_store()
        self.assertEqual(list(store), ["ok"])
        self.assertEqual(dropped, 2)

    def test_entry_count_capped_at_load_and_save(self):
        self.write_store({
            f"s{i}": {"text": "y",
                      "saved_at": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}"}
            for i in range(600)})
        store, dropped, _ = sp._load_store()
        self.assertEqual(len(store), sp._MAX_SNIPPETS)
        self.assertEqual(dropped, 100)
        result = sp.save_snippet("one-more", "x")
        self.assertIn("limit", result)
        self.assertIn("Nothing was saved", result)
        result = sp.save_snippet("s599", "replaced")
        self.assertIn("Saved snippet", result)

    def test_list_output_capped_with_remainder_named(self):
        self.write_store({
            f"s{i:03d}": {"text": "y", "saved_at": "2026-01-01T00:00:00"}
            for i in range(120)})
        out = sp.list_snippets()
        self.assertIn("Snippets (120):", out)
        self.assertIn("Showing the first 50 of 120", out)
        self.assertLess(len(out), 6000)

    def test_unknown_name_listing_capped(self):
        self.write_store({
            f"s{i:03d}": {"text": "y", "saved_at": ""}
            for i in range(120)})
        out = sp.delete_snippet("missing")
        self.assertIn("and 100 more", str(out))

    def test_huge_store_file_treated_as_damaged(self):
        self.path.write_bytes(b" " * (sp._MAX_STORE_BYTES + 1))
        store, dropped, corrupt = sp._load_store()
        self.assertEqual(store, {})
        self.assertTrue(corrupt)


class TestListingHonesty(SnippetStoreCase):
    def test_garbage_saved_at_reads_unknown(self):
        self.write_store({
            "a": {"text": "t", "saved_at": "not-a-date-at-all"},
            "b": {"text": "t", "saved_at": "2026-13-45T99:99"},
            "c": {"text": "t", "saved_at": "2026-06-01T10:00:00"}})
        out = sp.list_snippets()
        self.assertEqual(out.count("save date unknown"), 2)
        self.assertIn("saved 2026-06-01", out)
        self.assertNotIn("not-a-date", out)
        self.assertNotIn("2026-13-45", out)

    def test_placeholder_text_stored_verbatim(self):
        sp.save_snippet("greet", "Hi {name}, today is {date}")
        self.assertEqual(self.read_store()["greet"]["text"],
                         "Hi {name}, today is {date}")


class TestPasteHonesty(SnippetStoreCase):
    def paste_with_clip(self, clip_result):
        from core.desktop import control as hub
        from core.desktop import desktop_clipboard as dc

        dc.set_clipboard_backend(
            {"formats": {13: "IBAN DE00 1234".encode("utf-16-le")
                         + b"\x00\x00"}})
        self.addCleanup(dc.set_clipboard_backend, None)
        self.write_store({
            "bank": {"text": "IBAN DE00 1234", "saved_at": ""}})
        seen = {}

        def fake_write(text, exclude_history=False):
            seen["exclude_history"] = exclude_history
            seen["text"] = text
            return clip_result

        patches = [
            mock.patch.object(hub, "_input_blocked", return_value=None),
            mock.patch.object(hub, "write_clipboard", fake_write),
            mock.patch.object(hub, "press_hotkey",
                              return_value="Pressed hotkey: ctrl+v"),
            mock.patch("core.input_guard.typing_blocked_reason",
                       return_value=None),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        return sp.paste_snippet("bank"), seen

    def test_paste_requests_history_exclusion_and_discloses(self):
        out, seen = self.paste_with_clip(
            "Copied 13 character(s) to the clipboard. It was kept "
            "out of clipboard history and cloud clipboard sync.")
        self.assertTrue(seen["exclude_history"])
        self.assertIn("kept out of clipboard history", str(out))
        self.assertNotIn("IBAN", str(out))

    def test_paste_discloses_when_exclusion_unavailable(self):
        out, seen = self.paste_with_clip(
            "Copied 13 character(s) to the clipboard. Clipboard-"
            "history exclusion is not available on this system, "
            "so it may be in clipboard history and cloud "
            "clipboard sync.")
        self.assertTrue(seen["exclude_history"])
        self.assertIn("may be in clipboard history", str(out))

    def test_paste_unknown_name_is_failed_outcome(self):
        from core import tool_outcome
        out = sp.paste_snippet("missing")
        self.assertTrue(tool_outcome.is_outcome(out))
        self.assertEqual(out.kind, "failed")


class TestWriteClipboardExclusion(unittest.TestCase):
    def test_exclude_history_places_excluded_and_hides_preview(self):
        from core.desktop import control_system as cs
        from core.desktop import desktop_clipboard as dc
        dc.set_clipboard_backend({})
        self.addCleanup(dc.set_clipboard_backend, None)
        out = cs.write_clipboard("12 Example Street, Springfield",
                                 exclude_history=True)
        self.assertIn("kept out of clipboard history", out)
        self.assertNotIn("Example Street", out)


class TestMonitorBounds(unittest.TestCase):
    def test_broken_parameters_fall_back(self):
        for kwargs in ({"min_length": -5},
                       {"min_length": True},
                       {"min_length": "60"},
                       {"debounce_seconds": float("nan")},
                       {"debounce_seconds": float("inf")},
                       {"debounce_seconds": -1},
                       {"debounce_seconds": 0}):
            monitor = cm.ClipboardMonitor(**kwargs)
            self.assertGreaterEqual(monitor.min_length, 0)
            self.assertGreaterEqual(monitor.debounce_seconds, 0.05)

    def test_notice_tolerates_non_string(self):
        self.assertEqual(cm.clipboard_notice(None),
                         "Copied 0 characters to the clipboard.")
        self.assertEqual(cm.clipboard_notice(123),
                         "Copied 0 characters to the clipboard.")

    def test_stop_start_generation_invalidates_old_loop(self):
        monitor = cm.ClipboardMonitor()
        monitor.start()
        first = monitor._generation
        monitor.stop()
        monitor.start()
        self.addCleanup(monitor.stop)
        self.assertGreater(monitor._generation, first + 1)
        self.assertTrue(monitor._running)


if __name__ == "__main__":
    unittest.main()
