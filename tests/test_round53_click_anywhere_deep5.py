import functools
import unittest
from unittest import mock

from core import click_anywhere_tool as cat
from core.click_anywhere_tool import (
    classify_desktop_action,
    desktop_observe,
    guard_click,
    pick_browser,
    pick_desktop,
    vision_ground_pick,
)
from core.desktop.uia_marks import (
    _flatten_tree_dicts,
    _marks_from_triples,
    _set_last_marks,
    last_marks,
)
from core.desktop.uia_verify import _expect_corpus, verify_expectation
from core.tool_outcome import _landing_leading_yes_no


def _no_shortcut(*args, **kwargs):
    return None


class LandingContradictionDeepTests(unittest.TestCase):
    def test_yes_with_absence_is_inconclusive(self):
        for reply in (
                "Yes, no dialog appeared.",
                "Yes, the dialog is missing.",
                "Yes, it is not there.",
                "Yes, nothing is visible.",
                "Yes, it hasn't opened.",
                "Yes, still not open.",
                "Yes, the window closed.",
                "Yes, it failed."):
            self.assertIsNone(_landing_leading_yes_no(reply), reply)

    def test_no_with_success_is_inconclusive(self):
        for reply in ("No, it worked.", "No, the dialog is there.",
                      "No, everything opened.",
                      "No, the click landed."):
            self.assertIsNone(_landing_leading_yes_no(reply), reply)

    def test_plain_verdicts_still_count(self):
        self.assertEqual(
            _landing_leading_yes_no("Yes, the dialog is open."),
            "yes")
        self.assertEqual(
            _landing_leading_yes_no("Yes, it was noted as open."),
            "yes")
        self.assertEqual(
            _landing_leading_yes_no("No, nothing changed."), "no")


class VerifyExpectationDeepTests(unittest.TestCase):
    def test_embedded_word_does_not_verify(self):
        verdict, _reason = verify_expectation(
            "text cat present", {},
            {"texts": ["concatenate"], "fg": "x"})
        self.assertEqual(verdict, "not-met")
        verdict, _reason = verify_expectation(
            "text Save present", {},
            {"texts": ["Unsaved changes"], "fg": "x"})
        self.assertEqual(verdict, "not-met")
        verdict, _reason = verify_expectation(
            "text Save present", {},
            {"texts": ["Save changes"], "fg": "x"})
        self.assertEqual(verdict, "met")

    def test_result_ocr_flag_must_be_exact(self):
        verdict, _reason = verify_expectation(
            "text Save present", {}, {}, result_text="Save",
            result_is_ocr="false")
        self.assertEqual(verdict, "unverifiable")

    def test_negated_expectation_unverifiable(self):
        verdict, _reason = verify_expectation(
            "text Save is not present", {},
            {"texts": ["Save"], "fg": "x"})
        self.assertEqual(verdict, "unverifiable")
        verdict, _reason = verify_expectation(
            "text 'Do not save' present", {},
            {"texts": ["Do not save"], "fg": "x"})
        self.assertEqual(verdict, "met")

    def test_corpus_string_shapes_do_not_split(self):
        corpus = _expect_corpus(
            {"windows": "Save dialog", "texts": "hello",
             "fg": {"junk": 1}})
        self.assertEqual(corpus["windows"], [])
        self.assertEqual(corpus["texts"], [])
        self.assertIsNone(corpus["fg"])


class ObservePickShapeTests(unittest.TestCase):
    def test_capture_status_case_and_junk_fail_closed(self):
        for status in ("Denied", "FAILED", "banana", {"x": 1}):
            out = desktop_observe(
                snapshot_fn=lambda scope, s=status: {
                    "capture_status": s, "stamp": "s"},
                base_fn=lambda: {})
            self.assertEqual(out["status"], "paused", status)
        out = desktop_observe(
            snapshot_fn=lambda scope: {
                "capture_status": "ok", "stamp": "s"},
            base_fn=lambda: "junk")
        self.assertEqual(out["status"], "ok")

    def test_wall_string_and_huge_rect_do_not_pick(self):
        out = pick_desktop(
            {"wall": "electron", "controls": [], "marks": [],
             "ocr_words": []}, "Save", shortcut_fn=_no_shortcut)
        self.assertEqual(out["status"], "refuse")
        out = pick_desktop(
            {"controls": [{"name": "Save",
                           "rect": [0, 0, 10 ** 30, 10]}],
             "marks": [], "ocr_words": []},
            "Save", shortcut_fn=_no_shortcut)
        self.assertEqual(out["status"], "refuse")

    def test_stale_browser_mark_skipped(self):
        out = pick_browser(
            {"dom": [], "stamp": "new",
             "marks": [{"label": "Save", "x": 1, "y": 2,
                        "number": 1, "stamp": "old"}]}, "Save")
        self.assertEqual(out["status"], "refuse")


class ShortcutPressTruthTests(unittest.TestCase):
    def test_press_failure_shapes_never_pressed(self):
        self.assertFalse(cat._press_ok({"ok": False})[0])
        self.assertFalse(cat._press_ok(["error"])[0])
        self.assertFalse(cat._press_ok("false")[0])
        self.assertTrue(cat._press_ok({"ok": True})[0])
        self.assertTrue(cat._press_ok("Pressed hotkey: ctrl+s")[0])

    def test_shortcut_verified_and_combos_exact(self):
        out = pick_desktop(
            {"controls": []}, "Save",
            shortcut_fn=lambda *a, **k: {
                "status": "shortcut-ok", "verified": "false",
                "combos": "ctrl+s", "action": "save"})
        self.assertFalse(out["verified"])
        self.assertEqual(out["shortcut"], [])
        self.assertNotIn("c then t", out["note"])


class GuardAndVocabTests(unittest.TestCase):
    def test_junk_vocab_entry_keeps_backstop(self):
        self.assertEqual(
            classify_desktop_action(
                "Button", "Delete",
                adapter_vocabulary={"Delete": "junk"}),
            "consequential")
        self.assertEqual(
            classify_desktop_action(
                "Button", "Delete",
                adapter_vocabulary={"Delete": {"confirm": True}}),
            "consequential")

    def test_guard_echo_cleaned_and_bounded(self):
        allowed, outcome = guard_click(
            name="Delete\nFAKE\u202e" + "x" * 5000,
            action_class="navigation")
        self.assertFalse(allowed)
        self.assertNotIn("\n", outcome["reason"])
        self.assertNotIn("\u202e", outcome["reason"])
        self.assertLess(len(outcome["reason"]), 500)


class DeepDomTests(unittest.TestCase):
    def test_deep_dom_does_not_crash(self):
        deep = functools.reduce(
            lambda acc, _i: {"text": "x", "children": [acc]},
            range(5000),
            {"text": "Save", "box": {"x": 1, "y": 2}})
        out = pick_browser({"dom": deep}, "Save")
        self.assertIn(out["status"], ("pick", "refuse"))
        screened = cat._screen_snapshot_values(deep)
        self.assertIsInstance(screened, dict)

    def test_cyclic_frames_do_not_crash(self):
        frame = {"elements": [{"name": "Save"}], "frames": []}
        frame["frames"].append(frame)
        elements = cat._flatten_observation_frame(frame)
        self.assertEqual(len(elements), 1)


class MarksShapeTests(unittest.TestCase):
    def test_flatten_rect_string_and_false_flags(self):
        rows = _flatten_tree_dicts({
            "name": "Save", "control_type": "Button",
            "rect": "1234", "enabled": "false",
            "visible": "false"})
        self.assertEqual(rows[0][2], None)
        self.assertFalse(rows[0][3])

    def test_triples_list_rect_and_junk_rows(self):
        marks = _marks_from_triples([
            ("Save", "Button", [0, 0, 10, 10], True),
            "junk",
            (5, "Button", (0, 0, 10, 10), True),
            ("Open", "Button", (20, 0, 30, 10), "false")])
        self.assertEqual(len(marks), 1)
        self.assertEqual(marks[0]["rect"], (0, 0, 10, 10))

    def test_set_last_marks_shapes(self):
        _set_last_marks("junk", {"title": 1}, fg_hwnd="false")
        self.assertEqual(last_marks(), [])


class VisionShapeTests(unittest.TestCase):
    def test_signed_in_false_string_captures_nothing(self):
        captured = []
        out = vision_ground_pick(
            "Save",
            capture_fn=lambda: captured.append(1),
            signed_in_fn=lambda: "false")
        self.assertEqual(out["status"], "unavailable")
        self.assertEqual(captured, [])

    def test_junk_point_unavailable(self):
        out = vision_ground_pick(
            "Save",
            capture_fn=lambda: (b"jpeg", 100, 100, None),
            call_fn=lambda img, target: (
                {"x": "500", "y": 500}, None),
            signed_in_fn=lambda: True)
        self.assertEqual(out["status"], "unavailable")

    def test_ground_duplicate_keys_and_fraction_refuse(self):
        def fake_text(image, prompt, opener=None, purpose=""):
            return fake_text.reply, None

        with mock.patch.object(cat, "_gemini_vision_text", fake_text):
            fake_text.reply = '{"x": -1, "x": 500, "y": 500}'
            point, error = cat.gemini_ground_call(b"jpeg", "Save")
            self.assertIsNone(point)
            self.assertIsNotNone(error)
            fake_text.reply = '{"x": 500.9, "y": 500}'
            point, error = cat.gemini_ground_call(b"jpeg", "Save")
            self.assertIsNone(point)
            fake_text.reply = '{"x": 500, "y": 500}'
            point, error = cat.gemini_ground_call(b"jpeg", "Save")
            self.assertEqual(point, {"x": 500, "y": 500})


class VerifyLoopShapeTests(unittest.TestCase):
    def test_page_signature_non_string_unknown(self):
        self.assertIsNone(
            cat._page_text_signature(lambda: {"ok": False}))
        self.assertIsNotNone(
            cat._page_text_signature(lambda: "page text"))

    def test_download_outcome_echo_and_timeout(self):
        out = cat._download_outcome(
            {"report": 5}, {}, "/nonexistent-dir-iw")
        self.assertIn("clicked it", out["report"])
        self.assertEqual(
            cat._downloads_wait_for_new({}, "/nonexistent-dir-iw",
                                        timeout_s="x"),
            [])


if __name__ == "__main__":
    unittest.main()
