import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import click_anywhere_tool as ca
from core.desktop import control_plus_click as cpc
from core.desktop import control_system as cs
from core.desktop import uia_marks


def _vision_unavailable(target):
    return {"status": "unavailable", "reason": "no vision in test"}


def _table():
    return [{"monitor_id": "m1", "left": 0, "top": 0, "width": 1920,
             "height": 1080, "scale": 1.0}], ""


class TestOcrConfidenceGate(unittest.TestCase):
    def _words(self, confs):
        from PIL import Image

        class FakePT:
            @staticmethod
            def image_to_data(img, lang=None, config=None,
                              output_type=None):
                return {
                    "text": ["Save", "Delete", "Open", "Close"],
                    "conf": confs,
                    "left": [0, 200, 400, 600],
                    "top": [0, 0, 0, 0],
                    "width": [80, 80, 80, 80],
                    "height": [30, 30, 30, 30],
                }

        class Out:
            DICT = 1

        words, _note, _cached = cs._ocr_image_words(
            Image.new("L", (400, 100), 255), {}, FakePT, Out)
        return words

    def test_invalid_confidence_words_dropped_and_conf_carried(self):
        words = self._words([2, float("nan"), 95, 150])
        self.assertEqual([w["text"] for w in words], ["save", "open"])
        self.assertEqual(words[1]["conf"], 95.0)

    def test_low_confidence_word_never_clicks(self):
        words = [{"text": "save", "left": 0, "top": 0, "right": 80,
                  "bottom": 30, "conf": 12}]
        self.assertEqual(cpc._phrase_centres(words, ["save"]), [])
        self.assertEqual(
            cpc._phrase_centres(words, ["save"], min_conf=0.0),
            [(40, 15)])

    def test_degenerate_and_off_image_boxes_dropped(self):
        from PIL import Image

        class FakePT:
            @staticmethod
            def image_to_data(img, lang=None, config=None,
                              output_type=None):
                return {
                    "text": ["a", "b", "c"],
                    "conf": [90, 90, 90],
                    "left": [100, 0, 5000],
                    "top": [0, 0, 0],
                    "width": [-40, 50, 50],
                    "height": [20, 0, 20],
                }

        class Out:
            DICT = 1

        words, _note, _cached = cs._ocr_image_words(
            Image.new("L", (300, 100), 255), {}, FakePT, Out)
        self.assertEqual(words, [])

    def test_low_confidence_word_never_becomes_a_mark(self):
        marks = uia_marks.merge_ocr_marks([], [
            {"text": "save", "left": 0, "top": 0, "right": 80,
             "bottom": 30, "conf": 5},
            {"text": "open", "left": 200, "top": 0, "right": 280,
             "bottom": 30, "conf": 90},
        ])
        self.assertEqual([m["name"] for m in marks], ["open"])


class TestPhraseAdjacency(unittest.TestCase):
    def test_phrase_across_the_screen_is_not_a_match(self):
        words = [
            {"text": "save", "left": 0, "top": 0, "right": 60,
             "bottom": 30, "conf": 90},
            {"text": "changes", "left": 1500, "top": 900,
             "right": 1620, "bottom": 930, "conf": 90},
        ]
        self.assertEqual(
            cpc._phrase_centres(words, ["save", "changes"]), [])

    def test_adjacent_phrase_matches_and_punctuation_tolerated(self):
        words = [
            {"text": "Save", "left": 0, "top": 0, "right": 60,
             "bottom": 30, "conf": 90},
            {"text": "changes:", "left": 70, "top": 0, "right": 190,
             "bottom": 30, "conf": 90},
        ]
        self.assertEqual(
            cpc._phrase_centres(words, ["save", "changes"]),
            [(95, 15)])

    def test_duplicate_centres_are_one_match(self):
        word = {"text": "save", "left": 0, "top": 0, "right": 80,
                "bottom": 30, "conf": 90}
        self.assertEqual(
            cpc._phrase_centres([word, dict(word)], ["save"]),
            [(40, 15)])


class TestPickerShapesAndDisambiguation(unittest.TestCase):
    def test_flat_production_ocr_shape_picks_on_desktop(self):
        snap = {"stamp": "s1", "controls": [], "marks": [],
                "ocr_words": [{"text": "save", "left": 10, "top": 10,
                               "right": 90, "bottom": 40,
                               "conf": 90}]}
        picked = ca.pick_desktop(snap, "Save",
                                 vision_fn=_vision_unavailable)
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["rung"], "ocr")
        self.assertEqual(picked["candidate"]["x"], 50)

    def test_flat_production_ocr_shape_picks_in_browser(self):
        obs = {"dom": [], "marks": [],
               "ocr_words": [{"text": "save", "left": 10, "top": 10,
                              "right": 90, "bottom": 40, "conf": 90}]}
        picked = ca.pick_browser(obs, "Save",
                                 vision_fn=_vision_unavailable)
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["rung"], "ocr")

    def test_low_confidence_ocr_hit_does_not_pick(self):
        snap = {"stamp": "s1", "controls": [], "marks": [],
                "ocr_words": [{"text": "save", "left": 10, "top": 10,
                               "right": 90, "bottom": 40, "conf": 8}]}
        picked = ca.pick_desktop(snap, "Save",
                                 vision_fn=_vision_unavailable)
        self.assertEqual(picked["status"], "refuse")

    def test_punctuation_target_never_matches_unnamed_control(self):
        snap = {"stamp": "s1", "marks": [], "ocr_words": [],
                "controls": [{"name": "", "type": "Button",
                              "rect": [0, 0, 100, 50]}]}
        picked = ca.pick_desktop(snap, "!!!",
                                 vision_fn=_vision_unavailable)
        self.assertEqual(picked["status"], "refuse")

    def test_non_ascii_target_matches_its_own_control(self):
        snap = {"stamp": "s1", "marks": [], "ocr_words": [],
                "controls": [
                    {"name": "", "type": "Button",
                     "rect": [0, 0, 100, 50]},
                    {"name": "सहेजें", "type": "Button",
                     "rect": [200, 0, 300, 50]},
                ]}
        picked = ca.pick_desktop(snap, "सहेजें",
                                 vision_fn=_vision_unavailable)
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["candidate"]["x"], 250)

    def test_browser_exact_name_beats_substring(self):
        obs = {"marks": [], "ocr_words": [], "dom": [
            {"name": "Save As",
             "box": {"centre_x": 250, "centre_y": 20, "x": 200,
                     "y": 0, "width": 100, "height": 40}},
            {"name": "Save",
             "box": {"centre_x": 50, "centre_y": 20, "x": 0,
                     "y": 0, "width": 100, "height": 40}},
        ]}
        picked = ca.pick_browser(obs, "Save",
                                 vision_fn=_vision_unavailable)
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["candidate"]["name"], "Save")

    def test_browser_two_exact_names_still_ask(self):
        obs = {"marks": [], "ocr_words": [], "dom": [
            {"name": "Save",
             "box": {"centre_x": 50, "centre_y": 20, "x": 0,
                     "y": 0, "width": 100, "height": 40}},
            {"name": "Save",
             "box": {"centre_x": 250, "centre_y": 20, "x": 200,
                     "y": 0, "width": 100, "height": 40}},
        ]}
        picked = ca.pick_browser(obs, "Save",
                                 vision_fn=_vision_unavailable)
        self.assertEqual(picked["status"], "ask")

    def test_dom_centre_outside_its_box_is_not_a_candidate(self):
        obs = {"marks": [], "ocr_words": [], "dom": [
            {"name": "Save",
             "box": {"centre_x": 900, "centre_y": 20, "x": 0,
                     "y": 0, "width": 100, "height": 40}},
        ]}
        picked = ca.pick_browser(obs, "Save",
                                 vision_fn=_vision_unavailable)
        self.assertEqual(picked["status"], "refuse")

    def test_string_flags_read_honestly(self):
        self.assertFalse(ca._control_usable(
            {"name": "x", "visible": "false",
             "rect": [0, 0, 10, 10]})[0])
        self.assertTrue(ca._control_usable(
            {"name": "x", "disabled": "false",
             "rect": [0, 0, 10, 10]})[0])
        self.assertFalse(ca._control_usable(
            {"name": "x", "enabled": "false",
             "rect": [0, 0, 10, 10]})[0])

    def test_near_duplicate_ladder_points_are_one_click(self):
        picked = ca.click_ladder_pick([
            {"rung": "ocr", "x": 100, "y": 100, "confidence": 0.7,
             "label": "Save"},
            {"rung": "ocr", "x": 102, "y": 101, "confidence": 0.7,
             "label": "Save"},
        ])
        self.assertEqual(picked["status"], "pick")


class TestCoordinateMapping(unittest.TestCase):
    def test_fence_rejects_non_coordinate_shapes(self):
        for point in [(float("inf"), 5), (float("nan"), 5),
                      (True, 5), ("500", 5), (None, 5)]:
            ok, _detail = ca.desktop_point_fence(
                point[0], point[1], bounds=(0, 0, 1920, 1080))
            self.assertFalse(ok, point)

    def test_fence_rejects_unreadable_bounds(self):
        ok, detail = ca.desktop_point_fence(
            5, 5, bounds=(0, 0, float("inf"), 1080))
        self.assertFalse(ok)
        self.assertIn("could not be read", detail["reason"])

    def test_resolve_rejects_unknown_space_and_shapes(self):
        self.assertFalse(ca.resolve_click_point(
            10, 10, space="banana", table_fn=_table)["ok"])
        self.assertFalse(ca.resolve_click_point(
            float("inf"), 10, table_fn=_table)["ok"])
        self.assertFalse(ca.resolve_click_point(
            "500", 10, table_fn=_table)["ok"])

    def test_norm1000_out_of_range_refuses_not_clamps(self):
        resolved = ca.resolve_click_point(
            5000, -50, space="norm1000", table_fn=_table)
        self.assertFalse(resolved["ok"])
        self.assertIn("outside", resolved["reason"])

    def test_viewport_conversion_rejects_bad_terms(self):
        for terms in [
                {"client_rect": (0, 0, 800, 600),
                 "dpr_page": float("nan"), "s_window": 1.0},
                {"client_rect": (0, 0, 800, 600),
                 "dpr_page": 0, "s_window": 1.0},
                {"client_rect": (float("inf"), 0, 800, 600),
                 "dpr_page": 1.0, "s_window": 1.0},
        ]:
            self.assertFalse(
                ca._physical_to_viewport(100, 100,
                                         conversion=terms)["ok"],
                terms)
        self.assertFalse(ca._physical_to_viewport(
            float("inf"), 100, conversion={})["ok"])

    def test_scale_must_be_finite_and_sane(self):
        self.assertFalse(ca._scale_readable({"scale": float("inf")}))
        self.assertFalse(ca._scale_readable({"scale": True}))
        self.assertFalse(ca._scale_readable({"scale": "1.5"}))
        self.assertTrue(ca._scale_readable({"scale": 1.5}))


class TestVerifyGuards(unittest.TestCase):
    def test_toggle_words_cover_the_undoing_clicks(self):
        for name in ("Unsubscribe", "Unfollow", "Unlike",
                     "Unmute", "Disable notifications"):
            self.assertTrue(
                ca._click_is_state_change(name, "", ""), name)

    def test_word_rect_rejects_non_finite_shapes(self):
        self.assertIsNone(uia_marks._word_rect(
            {"text": "x", "rect": (0, 0, float("inf"), 10)}))
        self.assertIsNone(uia_marks._word_rect(
            {"text": "x", "left": True, "top": 0, "right": 10,
             "bottom": 10}))


if __name__ == "__main__":
    unittest.main()
