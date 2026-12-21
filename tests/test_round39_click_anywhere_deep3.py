import unittest

from core.click_anywhere_tool import re_ground_mark
from core.desktop.control_plus_click import _phrase_centres
from core.desktop.uia_marks import _flatten_tree_dicts, merge_ocr_marks
from core.tool_outcome import (
    _landing_leading_yes_no,
    _landing_normalised_contains,
    hands_landing_check,
)


def _word(text, left=100, top=100, right=200, bottom=130, conf=90):
    return {"text": text, "left": left, "top": top,
            "right": right, "bottom": bottom, "conf": conf}


class PhraseCentreShapeTests(unittest.TestCase):
    def test_conf_above_100_refused(self):
        self.assertEqual(
            _phrase_centres([_word("save", conf=150)], ["save"]), [])

    def test_string_conf_refused(self):
        self.assertEqual(
            _phrase_centres([_word("save", conf="90")], ["save"]), [])

    def test_infinite_coord_does_not_crash(self):
        word = _word("save", right=float("inf"))
        self.assertEqual(_phrase_centres([word], ["save"]), [])

    def test_nan_coord_does_not_crash(self):
        word = _word("save", left=float("nan"))
        self.assertEqual(_phrase_centres([word], ["save"]), [])

    def test_bool_and_string_coords_refused(self):
        self.assertEqual(
            _phrase_centres([_word("save", left=True)], ["save"]), [])
        self.assertEqual(
            _phrase_centres([_word("save", left="100")], ["save"]), [])

    def test_near_duplicate_centres_are_one_match(self):
        words = [_word("save"), _word("save", left=102, right=202)]
        self.assertEqual(
            _phrase_centres(words, ["save"]), [(150, 115)])

    def test_far_apart_matches_stay_ambiguous(self):
        words = [_word("save"), _word("save", left=400, right=500)]
        self.assertEqual(len(_phrase_centres(words, ["save"])), 2)


class LandingCheckTruthTests(unittest.TestCase):
    def test_ok_false_string_never_verifies_click(self):
        out = hands_landing_check(
            "click", "Save", "Clicked.", capture=lambda: b"x",
            describe=lambda image, q: {"ok": "false",
                                       "text": "yes it opened"})
        self.assertNotIn("confirmed", str(out))

    def test_ok_false_string_never_verifies_type(self):
        out = hands_landing_check(
            "type", "hello", "Typed.", capture=lambda: b"x",
            read_page=lambda image: {"ok": "false", "text": "hello"})
        self.assertNotIn("text is on screen", str(out))

    def test_contradicted_yes_is_inconclusive(self):
        self.assertIsNone(
            _landing_leading_yes_no("Yes, but nothing opened"))
        self.assertIsNone(
            _landing_leading_yes_no("Yes - actually no"))
        self.assertIsNone(
            _landing_leading_yes_no("No, but it opened"))

    def test_plain_yes_no_still_count(self):
        self.assertEqual(
            _landing_leading_yes_no("Yes, it opened."), "yes")
        self.assertEqual(
            _landing_leading_yes_no("No, it stayed closed."), "no")

    def test_substring_inside_word_is_not_a_landing(self):
        self.assertFalse(
            _landing_normalised_contains("concatenate", "cat"))
        self.assertTrue(
            _landing_normalised_contains("the cat sat", "cat"))


class MarksShapeTests(unittest.TestCase):
    def test_non_dict_marks_do_not_crash_merge(self):
        merged = merge_ocr_marks(["x", None], [_word("save")])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["name"], "save")

    def test_bad_cap_and_bad_id_do_not_crash_merge(self):
        marks = [{"id": "x", "name": "a", "rect": "bad"}]
        merged = merge_ocr_marks(marks, [_word("save")], cap="5")
        self.assertEqual(merged[-1]["name"], "save")

    def test_tree_infinite_rect_does_not_crash(self):
        triples = _flatten_tree_dicts(
            {"name": "a", "rect": (0, 0, float("inf"), 10)})
        self.assertEqual(triples[0][2], None)

    def test_deep_tree_does_not_crash(self):
        node = {"name": "a"}
        cur = node
        for _ in range(5000):
            cur["children"] = [{"name": "n"}]
            cur = cur["children"][0]
        self.assertTrue(_flatten_tree_dicts(node))

    def test_tree_children_string_ignored(self):
        triples = _flatten_tree_dicts(
            {"name": "a", "children": "xy"})
        self.assertEqual(len(triples), 1)


class ReGroundShapeTests(unittest.TestCase):
    def test_non_dict_observation_reobserves(self):
        mark = {"number": 1, "stamp": "s", "x": 5, "y": 6}
        self.assertEqual(
            re_ground_mark(mark, 123)["status"], "re-observe")

    def test_non_dict_mark_reobserves(self):
        self.assertEqual(
            re_ground_mark(123, {"stamp": "s"})["status"],
            "re-observe")


if __name__ == "__main__":
    unittest.main()
