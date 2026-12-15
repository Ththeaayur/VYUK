"""Phase 21 §3 — Live collaboration.

Three named chains, all composition: share my screen (anchor map
+ verify the local sharing indicator), present this (open +
slideshow + share), open our shared doc (real browser + visible
collaborator presence). Live Q&A rides the existing meeting
session's ask_live. The anchor map is data, not code; a missed
anchor is an honest ask, never a blind click (L-21-8). The
sharing confirmation is local state only (L-21-7).
"""

import json
import pathlib
import tempfile
import unittest

from core import phase21_tools as p21


class _CollabInjected(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self.clicked = []
        p21._PHASE21_INJECT["sleep"] = lambda s: None
        p21._PHASE21_INJECT["click_text"] = self._click
        p21._PHASE21_INJECT["hotkey"] = lambda k: (
            self.clicked.append(k) or f"Pressed hotkey: {k}")

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)

    def _click(self, text):
        self.clicked.append(text)
        if text in self._clickable:
            return f"Clicked '{text}' on screen at (10, 10)."
        return f"Could not find '{text}' anywhere on screen (OCR saw 5 word(s))."

    _clickable = frozenset()

    def _ok(self, out):
        data = json.loads(out)
        self.assertTrue(data["ok"], out)
        return data


class TestAnchorMap(unittest.TestCase):
    def test_every_app_has_share_stop_and_markers(self):
        for app, anchors in p21._SHARE_ANCHORS.items():
            self.assertTrue(anchors["share_names"], app)
            self.assertTrue(anchors["stop_names"], app)
            self.assertTrue(anchors["sharing_markers"], app)

    def test_resolve_meeting_app(self):
        key, err = p21._resolve_meeting_app("teams")
        self.assertEqual(key, "teams")
        self.assertIsNone(err)
        key, err = p21._resolve_meeting_app("Zoom")
        self.assertEqual(key, "zoom")
        _key, err = p21._resolve_meeting_app("webex")
        self.assertIn("Teams, Zoom and Meet", json.loads(err)["message"])


class TestShareScreen(_CollabInjected):
    _clickable = frozenset({"Share", "Stop sharing"})

    def test_share_verifies_the_indicator(self):
        p21._PHASE21_INJECT["verify"] = lambda app: True
        data = self._ok(p21.share_screen_handler(app="teams"))
        self.assertIn("You're sharing your screen", data["message"])
        self.assertIn("local sharing", data["message"])
        self.assertIn("Share", self.clicked)

    def test_share_without_indicator_is_not_claimed(self):
        p21._PHASE21_INJECT["verify"] = lambda app: False
        out = p21.share_screen_handler(app="teams")
        self.assertIn("can't see the 'you are sharing' indicator",
                      json.loads(out)["message"])

    def test_missed_anchor_asks_instead_of_clicking_blind(self):
        self._clickable = frozenset()
        out = p21.share_screen_handler(app="zoom")
        self.assertIn("can't find the share button",
                      json.loads(out)["message"])

    def test_share_with_source(self):
        self._clickable = frozenset({"Share", "Entire screen"})
        p21._PHASE21_INJECT["verify"] = lambda app: True
        data = self._ok(p21.share_screen_handler(
            app="teams", source="Entire screen"))
        self.assertIn("Entire screen", self.clicked)

    def test_stop_sharing_verifies_release(self):
        p21._PHASE21_INJECT["verify"] = lambda app: False
        data = self._ok(p21.stop_sharing_handler(app="teams"))
        self.assertIn("Stopped sharing", data["message"])
        self.assertIn("Stop sharing", self.clicked)

    def test_stop_sharing_still_showing_is_an_error(self):
        p21._PHASE21_INJECT["verify"] = lambda app: True
        out = p21.stop_sharing_handler(app="teams")
        self.assertIn("still there", json.loads(out)["message"])


class TestPresentAndDoc(_CollabInjected):
    _clickable = frozenset({"Share"})

    def test_present_opens_and_starts_slideshow(self):
        with tempfile.TemporaryDirectory() as tmp:
            deck = pathlib.Path(tmp) / "deck.pptx"
            deck.write_bytes(b"fake")
            p21._PHASE21_INJECT["open"] = lambda p: f"Opened {p}."
            data = self._ok(p21.present_file_handler(path=str(deck)))
            self.assertIn("Presenting 'deck.pptx'", data["message"])
            self.assertIn("f5", self.clicked)

    def test_present_missing_file_refuses(self):
        out = p21.present_file_handler(path="/tmp/nope.pptx")
        self.assertIn("No file", json.loads(out)["message"])

    def test_present_with_meeting_shares_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            deck = pathlib.Path(tmp) / "deck.pptx"
            deck.write_bytes(b"fake")
            p21._PHASE21_INJECT["open"] = lambda p: f"Opened {p}."
            p21._PHASE21_INJECT["verify"] = lambda app: True
            data = self._ok(p21.present_file_handler(
                path=str(deck), app="teams"))
            self.assertIn("sharing it in teams", data["message"])

    def test_next_slide(self):
        data = self._ok(p21.next_slide_handler())
        self.assertIn("sent the next-slide key", data["message"])
        self.assertIn("cannot confirm", data["message"])
        self.assertIn("Right", self.clicked)

    def test_open_shared_doc_with_collaborators(self):
        opened = []
        p21._PHASE21_INJECT["open_url"] = lambda u: (
            opened.append(u) or f"Opened {u}.")
        p21._PHASE21_INJECT["screen_text"] = lambda: (
            "anna is editing the doc\nsome text")
        data = self._ok(p21.open_shared_doc_handler(
            url="docs.google.com/document/d/abc"))
        self.assertIn("collaborators are visible", data["message"])
        self.assertTrue(opened[0].startswith("https://"))

    def test_open_shared_doc_without_presence_is_honest(self):
        p21._PHASE21_INJECT["open_url"] = lambda u: f"Opened {u}."
        p21._PHASE21_INJECT["screen_text"] = lambda: "untitled document"
        data = self._ok(p21.open_shared_doc_handler(
            url="https://docs.example.com/d/1"))
        self.assertIn("can't see collaborator cursors yet",
                      data["message"])

    def test_open_shared_doc_needs_a_link(self):
        out = p21.open_shared_doc_handler(url="")
        self.assertIn("Which shared doc", json.loads(out)["message"])


class TestMeetingQuestion(unittest.TestCase):
    def test_live_qa_uses_the_session(self):
        from core.meeting_live import LiveTranscript

        live = LiveTranscript()
        live.append("We decided to ship on Friday.",
                    source="microphone")
        p21._PHASE21_INJECT["ask_live"] = lambda q: (
            "From the transcript: we decided to ship on Friday."
            if "decide" in q else "That hasn't been said yet.")
        try:
            out = p21.meeting_question_handler(
                question="what did they just decide?")
            self.assertIn("ship on Friday", out)
        finally:
            p21._PHASE21_INJECT.pop("ask_live", None)

    def test_live_qa_without_meeting_is_honest(self):
        from core.meeting import get_session
        from core.meeting_live import LiveTranscript

        session = get_session()
        saved_live = session._live
        saved_error = session._live_engine_error
        session._live = LiveTranscript()
        session._live_engine_error = None
        try:
            out = p21.meeting_question_handler(
                question="what did they decide?")
        finally:
            session._live = saved_live
            session._live_engine_error = saved_error
        self.assertIn("No meeting in progress", out)


if __name__ == "__main__":
    unittest.main()
