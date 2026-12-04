"""Click-anywhere reliability (click-anywhere-vision): the five
fixes — scroll-into-view / bring-to-front before clicking,
vision grounding (screenshot -> Gemini, signed-in only),
the verify-and-retry loop, per-monitor DPI-aware
coordinates, and asking instead of guessing on ambiguity.

Every test here runs offscreen on Linux (no Windows machine,
no live browser, no network): the browser and desktop seams
are stubbed at the module level, and the Gemini call is
stubbed at the opener. The privacy gate is pinned by a test:
signed out, the capture function is never called.
"""

import json
import os
import pathlib
import shutil
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

TREE = pathlib.Path(__file__).resolve().parent.parent

from core import click_anywhere_tool as _ca  # noqa: E402


# -- ladder ties -------------------------------------------------------

class TestLadderTie(unittest.TestCase):
    def test_tie_at_top_rung_asks_with_candidates(self):
        cands = [
            {"rung": "dom_box", "x": 10, "y": 20, "confidence": 0.9,
             "label": "Save"},
            {"rung": "dom_box", "x": 300, "y": 400, "confidence": 0.88,
             "label": "Save"},
        ]
        picked = _ca.click_ladder_pick(cands)
        self.assertEqual(picked["status"], "ask")
        self.assertEqual(picked["rung"], "dom_box")
        self.assertEqual(len(picked["candidates"]), 2)
        self.assertIn("Save", picked["announce"])
        self.assertIn("first", picked["announce"])
        self.assertIn("second", picked["announce"])
        # No coordinates are read aloud in the question.
        self.assertNotIn("300", picked["announce"])
        self.assertNotIn("400", picked["announce"])

    def test_clear_confidence_gap_picks_the_winner(self):
        cands = [
            {"rung": "dom_box", "x": 10, "y": 20, "confidence": 0.9,
             "label": "Save"},
            {"rung": "dom_box", "x": 300, "y": 400, "confidence": 0.7,
             "label": "Save"},
        ]
        picked = _ca.click_ladder_pick(cands)
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["candidate"]["x"], 10)

    def test_same_point_twice_is_one_click_not_a_tie(self):
        cands = [
            {"rung": "dom_box", "x": 10, "y": 20, "confidence": 0.9,
             "label": "Save"},
            {"rung": "uia_name", "x": 10, "y": 20, "confidence": 0.95,
             "label": "Save"},
        ]
        picked = _ca.click_ladder_pick(cands)
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["candidate"]["x"], 10)

    def test_different_rungs_never_tie(self):
        cands = [
            {"rung": "uia_name", "x": 300, "y": 400, "confidence": 0.99,
             "label": "Save"},
            {"rung": "dom_box", "x": 10, "y": 20, "confidence": 0.6,
             "label": "Save"},
        ]
        picked = _ca.click_ladder_pick(cands)
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["rung"], "dom_box")

    def test_different_labels_are_named_in_the_question(self):
        cands = [
            {"rung": "mark", "x": 10, "y": 20, "confidence": 0.85,
             "label": "Save"},
            {"rung": "mark", "x": 300, "y": 400, "confidence": 0.85,
             "label": "Submit"},
        ]
        picked = _ca.click_ladder_pick(cands)
        self.assertEqual(picked["status"], "ask")
        self.assertIn("Save", picked["announce"])
        self.assertIn("Submit", picked["announce"])


# -- picker ambiguity + vision wiring ----------------------------------

class TestPickerAmbiguityAndVision(unittest.TestCase):
    def _dom_obs(self, boxes):
        children = []
        for (x, y) in boxes:
            children.append({"tag": "button", "role": "button",
                             "attrs": {}, "children": [],
                             "text": "Save", "box": {"x": x, "y": y}})
        return {"dom": {"tag": "div", "role": None, "attrs": {},
                        "children": children, "text": ""},
                "marks": [], "ocr_words": []}

    def test_pick_browser_ambiguity_asks_with_candidates(self):
        picked = _ca.pick_browser(
            self._dom_obs([(10, 20), (300, 400)]), "Save")
        self.assertEqual(picked["status"], "ask")
        self.assertEqual(len(picked["candidates"]), 2)

    def test_pick_browser_single_match_still_picks(self):
        picked = _ca.pick_browser(self._dom_obs([(10, 20)]), "Save")
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["rung"], "dom_box")

    def test_pick_desktop_mark_tie_asks(self):
        snap = {"stamp": "s1", "controls": [], "marks": [
            {"number": 1, "stamp": "s1", "x": 10, "y": 20,
             "label": "Save"},
            {"number": 2, "stamp": "s1", "x": 300, "y": 400,
             "label": "Save"}],
            "ocr_words": []}
        picked = _ca.pick_desktop(snap, "Save")
        self.assertEqual(picked["status"], "ask")
        self.assertEqual(len(picked["candidates"]), 2)

    def test_pick_browser_vision_pick_is_last_rung(self):
        def _vision(text):
            return {"status": "pick", "rung": "vision",
                    "candidate": {"x": 250, "y": 250,
                                  "confidence": 0.75, "label": text,
                                  "name": text, "role": ""},
                    "action_class": "navigation", "role": "",
                    "name": text}

        empty = {"dom": {"tag": "div", "role": None, "attrs": {},
                         "children": [], "text": ""},
                 "marks": [], "ocr_words": []}
        picked = _ca.pick_browser(empty, "Save", vision_fn=_vision)
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["rung"], "vision")

    def test_pick_browser_vision_unavailable_carries_note(self):
        def _vision(text):
            return {"status": "unavailable",
                    "reason": "not signed in with Google"}

        empty = {"dom": {"tag": "div", "role": None, "attrs": {},
                         "children": [], "text": ""},
                 "marks": [], "ocr_words": []}
        picked = _ca.pick_browser(empty, "Save", vision_fn=_vision)
        self.assertEqual(picked["status"], "refuse")
        self.assertIn("not signed in", picked.get("vision_note", ""))

    def test_pick_desktop_ambiguity_refusal_stands_vision_never_overrides(self):
        # UIA tier ambiguity refuses before vision: vision is the
        # last rung for "nothing matched", never a tie-breaker.
        seen = []
        snap = {"stamp": "s1", "controls": [
            {"name": "Save", "type": "Button", "rect": (0, 0, 10, 10)},
            {"name": "Save", "type": "Button", "rect": (20, 20, 40, 40)},
        ], "marks": [], "ocr_words": []}
        picked = _ca.pick_desktop(
            snap, "Save",
            vision_fn=lambda text: seen.append(text) or {
                "status": "pick", "rung": "vision",
                "candidate": {"x": 1, "y": 1, "confidence": 0.75,
                              "label": text, "name": text, "role": ""},
                "action_class": "navigation", "role": "",
                "name": text})
        self.assertEqual(picked["status"], "refuse")
        self.assertEqual(picked.get("rule"), "ambiguous-tier")
        self.assertEqual(seen, [])


# -- extension: pre-scroll + verify ------------------------------------

class _FakeExtension:
    """A stubbed add-on: records every command, answers reads
    from a script, scrolls and clicks land."""

    def __init__(self, reads=None, scroll_ok=True):
        self.sent = []
        self.reads = list(reads or [])
        self.scroll_ok = scroll_ok

    def __call__(self, command):
        self.sent.append(dict(command))
        action = command.get("action")
        if action == "read":
            text = self.reads.pop(0) if self.reads else "page"
            return {"ok": True, "status": "read", "report": text}
        if action == "scroll":
            if self.scroll_ok:
                return {"ok": True, "status": "scrolled",
                        "report": "Scrolled to it."}
            return {"ok": False, "error": "no such element"}
        if action == "click":
            return {"ok": True, "status": "clicked",
                    "report": "Clicked 'Save'."}
        if action == "type":
            return {"ok": True, "status": "typed",
                    "report": "Filled 'Search'."}
        return {"ok": False, "error": "unknown act"}


class TestExtensionPreScroll(unittest.TestCase):
    def test_click_scrolls_first_then_clicks(self):
        fake = _FakeExtension(reads=["before", "after"])
        with mock.patch.object(_ca, "_extension_send", fake):
            result = _ca._extension_act(
                "click", "Save", "dom", "", "Save", "", False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "clicked")
        # Order: scroll first, then the verify loop's
        # before-signature read, the click, the after-read.
        acts = [c.get("action") for c in fake.sent]
        self.assertEqual(acts, ["scroll", "read", "click", "read"])
        scroll = fake.sent[0]
        self.assertEqual(scroll["name"], "Save")
        self.assertEqual(scroll["by"], "dom")
        self.assertNotIn("text", scroll)

    def test_type_scrolls_first_then_types(self):
        fake = _FakeExtension()
        with mock.patch.object(_ca, "_extension_send", fake):
            result = _ca._extension_act(
                "type", "Search", "dom", "", "Search", "hello", False)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "typed")
        acts = [c.get("action") for c in fake.sent]
        self.assertEqual(acts, ["scroll", "type"])
        self.assertEqual(fake.sent[1].get("text"), "hello")

    def test_scroll_failure_clicks_nothing(self):
        fake = _FakeExtension(scroll_ok=False)
        with mock.patch.object(_ca, "_extension_send", fake):
            result = _ca._extension_act(
                "click", "Save", "dom", "", "Save", "", False)
        self.assertFalse(result["ok"])
        self.assertEqual(result.get("rule"), "extension-scroll-failed")
        self.assertEqual([c.get("action") for c in fake.sent],
                         ["scroll"])

    def test_point_click_verifies_without_scroll(self):
        # A confirmed raw point has no element to scroll to — it
        # clicks through the verify loop directly.
        fake = _FakeExtension(reads=["before", "after"])
        with mock.patch.object(_ca, "_extension_send", fake):
            result = _ca._extension_act(
                "click", "100,200", "point", "", "", "", True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "clicked")
        self.assertEqual(result.get("effect_seen"), True)
        self.assertNotIn("scroll",
                         [c.get("action") for c in fake.sent])


class TestExtensionVerify(unittest.TestCase):
    def test_effect_seen_true_when_page_changes(self):
        fake = _FakeExtension(reads=["before", "after"])
        with mock.patch.object(_ca, "_extension_send", fake):
            result = _ca._extension_click_with_verify(
                {"action": "click", "by": "dom", "name": "Save",
                 "role": "", "text": "Save"},
                {"action": "scroll", "by": "dom", "name": "Save",
                 "role": ""},
                action="click", target="Save", by="dom")
        self.assertTrue(result["ok"])
        self.assertEqual(result.get("effect_seen"), True)
        clicks = [c for c in fake.sent
                  if c.get("action") == "click"]
        self.assertEqual(len(clicks), 1)

    def test_no_change_retries_once_then_reports_effect_seen_false(self):
        fake = _FakeExtension(reads=["same", "same", "same"])
        with mock.patch.object(_ca, "_extension_send", fake):
            result = _ca._extension_click_with_verify(
                {"action": "click", "by": "dom", "name": "Save",
                 "role": "", "text": "Save"},
                {"action": "scroll", "by": "dom", "name": "Save",
                 "role": ""},
                action="click", target="Save", by="dom")
        # The landed click is never re-reported as a failure.
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "clicked")
        self.assertEqual(result.get("effect_seen"), False)
        self.assertIn("unchanged after two tries", result["report"])
        clicks = [c for c in fake.sent
                  if c.get("action") == "click"]
        self.assertEqual(len(clicks), 2)
        scrolls = [c for c in fake.sent
                   if c.get("action") == "scroll"]
        self.assertEqual(len(scrolls), 1)  # fresh scroll before retry

    def test_unreadable_page_reports_effect_unknown(self):
        fake = _FakeExtension(reads=[])
        with mock.patch.object(_ca, "_extension_send",
                               side_effect=lambda cmd: (
                                   {"ok": False, "error": "no add-on"}
                                   if cmd.get("action") == "read"
                                   else fake(cmd))):
            result = _ca._extension_click_with_verify(
                {"action": "click", "by": "dom", "name": "Save",
                 "role": "", "text": "Save"},
                None, action="click", target="Save", by="dom")
        self.assertTrue(result["ok"])
        self.assertEqual(result.get("effect_seen"), None)


# -- CDP: verify loop --------------------------------------------------

class TestCdpVerify(unittest.TestCase):
    def _run(self, read_texts, click_text="Clicked 'Next'. "
             "The page looks unchanged."):
        reads = list(read_texts)
        clicks = []

        def _click(target, by="text", confirm=False):
            clicks.append((target, by, confirm))
            return click_text

        def _read(kind, query=None):
            return reads.pop(0) if reads else "page"

        with mock.patch("core.browser_dispatch.browser_click",
                        side_effect=_click), \
                mock.patch("core.browser_dispatch.browser_read",
                           side_effect=_read):
            result = _ca._cdp_click_with_verify(
                "Next", "text", action="click", target="Next",
                by="dom")
        return result, clicks

    def test_effect_seen_true_when_page_changes(self):
        result, clicks = self._run(["before", "after"])
        self.assertTrue(result["ok"])
        self.assertEqual(result.get("effect_seen"), True)
        self.assertEqual(len(clicks), 1)

    def test_no_change_retries_once_then_reports_effect_seen_false(self):
        result, clicks = self._run(["same", "same", "same"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "clicked")
        self.assertEqual(result.get("effect_seen"), False)
        self.assertIn("unchanged after two tries", result["report"])
        self.assertEqual(len(clicks), 2)

    def test_failed_click_does_not_verify_or_retry(self):
        result, clicks = self._run(
            ["before"], click_text="No such element 'Next'.")
        self.assertFalse(result["ok"])
        self.assertEqual(len(clicks), 1)


# -- DPI-aware coordinates ---------------------------------------------

def _table_150():
    return [{"left": 0, "top": 0, "width": 1920, "height": 1080,
             "scale_x": 1.5, "scale_y": 1.5, "monitor_id": "MON1",
             "primary": True}], ""


class TestResolveClickPoint(unittest.TestCase):
    def test_logical_to_physical_at_150_percent(self):
        resolved = _ca.resolve_click_point(
            640, 360, space="logical", table_fn=_table_150)
        self.assertTrue(resolved["ok"])
        self.assertEqual(resolved["point"], (960, 540))
        self.assertEqual(resolved["monitor"], "MON1")

    def test_physical_outside_every_monitor_refuses(self):
        resolved = _ca.resolve_click_point(
            2000, 100, space="physical", table_fn=_table_150)
        self.assertFalse(resolved["ok"])
        self.assertIn("2000", resolved["reason"])
        self.assertIn("outside every monitor", resolved["reason"])

    def test_norm1000_maps_through_virtual_bounds(self):
        resolved = _ca.resolve_click_point(
            250, 250, space="norm1000", table_fn=_table_150)
        self.assertTrue(resolved["ok"])
        self.assertEqual(resolved["point"], (480, 270))

    def test_unreadable_scale_refuses_rather_than_guessing(self):
        def _table():
            return [{"left": 0, "top": 0, "width": 1920,
                     "height": 1080, "monitor_id": "MON1"}], ""

        resolved = _ca.resolve_click_point(
            100, 100, space="physical", table_fn=_table)
        self.assertFalse(resolved["ok"])
        self.assertIn("unreadable scale", resolved["reason"])

    def test_no_monitor_table_passes_through_unvalidated(self):
        resolved = _ca.resolve_click_point(
            100, 100, space="physical",
            table_fn=lambda: ([], "no monitor table"))
        self.assertTrue(resolved["ok"])
        self.assertEqual(resolved["point"], (100, 100))
        self.assertIn("unvalidated", resolved.get("note", ""))

    def test_non_coordinate_refuses(self):
        resolved = _ca.resolve_click_point(
            "somewhere", 100, space="physical",
            table_fn=_table_150)
        self.assertFalse(resolved["ok"])


# -- bring-to-front ----------------------------------------------------

class TestBringToFront(unittest.TestCase):
    def _windows(self):
        return {"ok": True, "windows": [
            {"handle": 11, "title": "Top", "left": 0, "top": 0,
             "width": 800, "height": 600, "monitor": 0},
            {"handle": 22, "title": "Below", "left": 0, "top": 0,
             "width": 800, "height": 600, "monitor": 0}]}

    def test_topmost_window_containing_point_is_focused(self):
        focused = []

        def _focus(handle):
            focused.append(handle)
            return {"ok": True}

        attempted, ok, detail = _ca.bring_window_at_point_to_front(
            100, 100, list_fn=self._windows, focus_fn=_focus)
        self.assertTrue(attempted)
        self.assertTrue(ok)
        self.assertEqual(focused, [11])
        self.assertEqual(detail.get("window"), "Top")

    def test_no_window_contains_point_attempts_nothing(self):
        focused = []
        attempted, ok, detail = _ca.bring_window_at_point_to_front(
            900, 700, list_fn=self._windows,
            focus_fn=lambda h: focused.append(h) or {"ok": True})
        self.assertFalse(attempted)
        self.assertTrue(ok)
        self.assertEqual(focused, [])

    def test_focus_refusal_reports_no_click(self):
        attempted, ok, detail = _ca.bring_window_at_point_to_front(
            100, 100, list_fn=self._windows,
            focus_fn=lambda h: {"ok": False,
                                "reason": "Windows refused"})
        self.assertTrue(attempted)
        self.assertFalse(ok)
        # The focus function's own refusal is carried through.
        self.assertIn("Windows refused", detail["reason"])


# -- visible click with verify -----------------------------------------

class TestVisibleClickWithVerify(unittest.TestCase):
    def test_landed_click_calls_visible_click_once_positionally(self):
        with mock.patch.object(
                _ca, "visible_click",
                return_value=(True, {"point": (100, 100)})) as vc, \
                mock.patch.object(_ca, "_foreground_title",
                                  return_value=None):
            result = _ca._visible_click_with_verify(
                100, 100, route="desktop", target="Save")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "clicked")
        self.assertEqual(result.get("effect_seen"), None)
        vc.assert_called_once()
        self.assertEqual(vc.call_args.args, (100, 100))
        self.assertIn("clicked the raw point (100, 100)",
                      result["report"])

    def test_foreground_change_is_effect_seen_true(self):
        with mock.patch.object(
                _ca, "visible_click",
                return_value=(True, {"point": (100, 100)})), \
                mock.patch.object(
                    _ca, "_foreground_title",
                    side_effect=["Notepad", "Settings"]):
            result = _ca._visible_click_with_verify(
                100, 100, route="desktop", target="Save")
        self.assertEqual(result.get("effect_seen"), True)

    def test_no_foreground_change_retries_once_then_reports_false(self):
        with mock.patch.object(
                _ca, "visible_click",
                return_value=(True, {"point": (100, 100)})) as vc, \
                mock.patch.object(
                    _ca, "_foreground_title",
                    side_effect=["Notepad", "Notepad", "Notepad"]):
            result = _ca._visible_click_with_verify(
                100, 100, route="desktop", target="Save")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "clicked")
        self.assertEqual(result.get("effect_seen"), False)
        self.assertIn("nothing visibly changed after two tries",
                      result["report"])
        self.assertEqual(vc.call_count, 2)

    def test_failed_click_fails_with_the_click_reason(self):
        with mock.patch.object(
                _ca, "visible_click",
                return_value=(False, {"reason": "no cursor"})), \
                mock.patch.object(_ca, "_foreground_title",
                                  return_value=None):
            result = _ca._visible_click_with_verify(
                100, 100, route="desktop", target="Save")
        self.assertFalse(result["ok"])
        self.assertEqual(result.get("rule"), "visible-click-failed")


# -- vision grounding: the gate, the call, the pick --------------------

class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def read(self, n=-1):
        if n is not None and n > 0:
            return self._payload[:n]
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _gemini_payload(text):
    return json.dumps({"candidates": [{"content": {"parts": [
        {"text": text}]}}]}).encode("utf-8")


class TestVisionGate(unittest.TestCase):
    def test_signed_out_never_captures(self):
        called = []

        def _capture():
            called.append(1)
            return (b"jpeg-bytes", 800, 600, (0, 0, 800, 600))

        def _call(image_bytes, text):
            raise AssertionError("the Gemini call must not run")

        result = _ca.vision_ground_pick(
            "Save", capture_fn=_capture, call_fn=_call,
            signed_in_fn=lambda: False)
        self.assertEqual(result["status"], "unavailable")
        self.assertEqual(called, [])
        self.assertIn("not signed in", result["reason"])

    def test_signed_in_pick_maps_norm1000_to_physical(self):
        shot = (b"fake-jpeg", 800, 600, (0, 0, 800, 600))
        result = _ca.vision_ground_pick(
            "Save", capture_fn=lambda: shot,
            signed_in_fn=lambda: True,
            call_fn=lambda img, text: ({"x": 250, "y": 250}, None))
        self.assertEqual(result["status"], "pick")
        self.assertEqual(result["rung"], "vision")
        self.assertEqual(result["candidate"]["x"], 250)
        self.assertEqual(result["candidate"]["y"], 250)

    def test_not_visible_is_unavailable_not_an_error(self):
        shot = (b"fake-jpeg", 800, 600, (0, 0, 800, 600))
        result = _ca.vision_ground_pick(
            "Save", capture_fn=lambda: shot,
            signed_in_fn=lambda: True,
            call_fn=lambda img, text: (None, None))
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("could not see", result["reason"])

    def test_call_error_is_unavailable_with_the_reason(self):
        shot = (b"fake-jpeg", 800, 600, (0, 0, 800, 600))
        result = _ca.vision_ground_pick(
            "Save", capture_fn=lambda: shot,
            signed_in_fn=lambda: True,
            call_fn=lambda img, text: (
                None, "Gemini refused the grounding call (HTTP 429)"))
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("429", result["reason"])

    def test_capture_failure_is_unavailable(self):
        def _capture():
            return None, "the screenshot failed (no frame)"

        result = _ca.vision_ground_pick(
            "Save", capture_fn=_capture, signed_in_fn=lambda: True,
            call_fn=lambda img, text: ({"x": 1, "y": 1}, None))
        self.assertEqual(result["status"], "unavailable")
        self.assertIn("screenshot failed", result["reason"])


class TestGeminiGroundCall(unittest.TestCase):
    def _run(self, text, token="tok-test"):
        requests = []

        def _opener(req, timeout=None):
            requests.append(req)
            return _FakeResponse(_gemini_payload(text))

        with mock.patch("core.gemini_oauth.get_access_token",
                        return_value=token):
            point, error = _ca.gemini_ground_call(
                b"fake-jpeg", "Save", opener=_opener)
        return point, error, requests

    def test_parses_canned_json_and_sends_bearer_plus_image(self):
        point, error, requests = self._run('{"x": 500, "y": 250}')
        self.assertIsNone(error)
        self.assertEqual(point, {"x": 500, "y": 250})
        self.assertEqual(len(requests), 1)
        req = requests[0]
        self.assertEqual(req.get_header("Authorization"),
                         "Bearer tok-test")
        body = json.loads(req.data.decode("utf-8"))
        part = body["contents"][0]["parts"][1]["inline_data"]
        self.assertEqual(part["mime_type"], "image/jpeg")
        self.assertTrue(part["data"])
        self.assertEqual(
            body["generationConfig"]["temperature"], 0.0)
        self.assertIn("gemini-2.0-flash", req.full_url)
        # The token never appears in the URL or the body.
        self.assertNotIn("tok-test", req.full_url)
        self.assertNotIn("tok-test", req.data.decode("utf-8"))

    def test_not_visible_minus_one_is_not_an_error(self):
        point, error, _ = self._run('{"x": -1, "y": -1}')
        self.assertIsNone(point)
        self.assertIsNone(error)

    def test_bad_json_is_unavailable(self):
        point, error, _ = self._run('not json at all')
        self.assertIsNone(point)
        self.assertIn("not JSON", error)

    def test_out_of_range_is_unavailable(self):
        point, error, _ = self._run('{"x": 1200, "y": 50}')
        self.assertIsNone(point)
        self.assertIn("outside 0", error)

    def test_no_token_sends_nothing(self):
        requests = []

        def _opener(req, timeout=None):
            requests.append(req)
            return _FakeResponse(_gemini_payload('{"x": 1, "y": 1}'))

        with mock.patch("core.gemini_oauth.get_access_token",
                        return_value=None):
            point, error = _ca.gemini_ground_call(
                b"fake-jpeg", "Save", opener=_opener)
        self.assertIsNone(point)
        self.assertIn("not signed in", error)
        self.assertEqual(requests, [])


class TestCaptureGroundingShot(unittest.TestCase):
    def test_capture_fn_seam_returns_the_shot(self):
        shot = (b"jpeg-bytes", 800, 600, (0, 0, 800, 600))
        result = _ca.capture_grounding_shot(
            capture_fn=lambda: shot)
        self.assertEqual(result, shot)

    def test_capture_fn_failure_is_a_reason_not_a_raise(self):
        def _boom():
            raise RuntimeError("camera gone")

        shot, reason = _ca.capture_grounding_shot(capture_fn=_boom)
        self.assertIsNone(shot)
        self.assertIn("could not be taken", reason)

    def test_real_path_returns_a_two_tuple(self):
        # No display on this machine: the real path fails
        # gracefully (or, on a machine with a screen, returns a
        # JPEG) — either way it is a 2-tuple, never a raise.
        result = _ca.capture_grounding_shot()
        self.assertIsInstance(result, tuple)
        self.assertEqual(len(result), 2)


# -- extension JS ------------------------------------------------------

class TestActJs(unittest.TestCase):
    def _text(self):
        return (TREE / "browser_extension" / "act.js").read_text(
            encoding="utf-8")

    def test_do_type_scrolls_into_view(self):
        text = self._text()
        do_type = text.split("function doType()")[1].split(
            "function doRead()")[0]
        self.assertIn("scrollIntoView", do_type)

    def test_do_scroll_resolves_ref_selector_and_name(self):
        text = self._text()
        do_scroll = text.split("function doScroll()")[1].split(
            "var action =")[0]
        self.assertIn("descriptor.ref", do_scroll)
        self.assertIn("descriptor.selector", do_scroll)
        self.assertIn("descriptor.name", do_scroll)

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_act_js_parses(self):
        import subprocess

        proc = subprocess.run(
            ["node", "--check",
             str(TREE / "browser_extension" / "act.js")],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)


if __name__ == "__main__":
    unittest.main()
