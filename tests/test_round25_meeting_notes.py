import time
import unittest

from core import summary as sm
from core.daily_meeting import (
    MeetingGate,
    _extract_action_items,
    produce_meeting_notes,
)

_SEGMENTS = [
    {"start": 0.0, "end": 10.0,
     "text": "Priya said the budget was not approved for the launch."},
    {"start": 10.0, "end": 20.0,
     "text": "Rahul will review the launch checklist with the team."},
]


class TestActionExtractionGrounding(unittest.TestCase):
    def test_substring_verbs_do_not_invent_items(self):
        transcript = "\n".join([
            "The recall of the product was discussed at length today.",
            "She emailed the report yesterday already.",
            "The homeowner association sent a letter about dues.",
            "The sender address looked suspicious to everyone.",
        ])
        self.assertEqual(_extract_action_items(transcript), [])

    def test_questions_and_negations_are_not_items(self):
        transcript = "\n".join([
            "Should we send the contract to legal?",
            "We must not ship the broken build on Friday.",
            "Nobody needs to do anything about the old logo.",
            "Action: Priya to send the deck by Friday.",
        ])
        self.assertEqual(
            _extract_action_items(transcript),
            ["Action: Priya to send the deck by Friday."])

    def test_items_are_bounded(self):
        many = "\n".join(
            "We must do task number %d soon." % n for n in range(500))
        self.assertEqual(len(_extract_action_items(many)), 50)
        long_line = "We must " + "x" * 5000
        item = _extract_action_items(long_line)[0]
        self.assertLessEqual(len(item), 301)
        self.assertTrue(item.endswith("…"))

    def test_case_variant_duplicates_collapse(self):
        transcript = ("Action: send the deck.\n"
                      "action: send the deck.")
        self.assertEqual(len(_extract_action_items(transcript)), 1)

    def test_item_spanning_segments_keeps_whole_sentence(self):
        segments = [
            {"start": 0.0, "end": 5.0, "text": "Action: Priya to send"},
            {"start": 5.0, "end": 9.0, "text": "the deck by Friday."},
        ]
        result = sm.summarise_segments(
            segments, source={"kind": "recording", "location": "x"})
        items = result["summary"]["decisions_action_items"]
        self.assertEqual(
            items,
            [{"text": "Action: Priya to send the deck by Friday.",
              "timestamp": "[00:00]"}])


class TestPolishInventedContentGuard(unittest.TestCase):
    def test_negation_flip_is_dropped(self):
        checked = sm.polish_post_check(
            "The budget was approved for the launch.", _SEGMENTS)
        self.assertEqual(checked["kept"], [])
        self.assertIn("negated", checked["dropped"][0]["reason"])

    def test_invented_decision_verb_is_dropped(self):
        checked = sm.polish_post_check(
            "The team decided the budget for the launch.", _SEGMENTS)
        self.assertEqual(checked["kept"], [])

    def test_invented_date_and_spelled_number_are_dropped(self):
        checked = sm.polish_post_check(
            "Rahul will review the checklist tomorrow with fifty "
            "people.", _SEGMENTS)
        self.assertEqual(checked["kept"], [])
        checked = sm.polish_post_check(
            "Rahul reviews the checklist on friday with the team.",
            _SEGMENTS)
        self.assertEqual(checked["kept"], [])

    def test_single_quoted_misquote_is_dropped(self):
        checked = sm.polish_post_check(
            "Rahul said 'the budget is approved' to the team.",
            _SEGMENTS)
        self.assertEqual(checked["kept"], [])
        self.assertIn("not verbatim", checked["dropped"][0]["reason"])

    def test_grounded_rewrite_is_kept(self):
        checked = sm.polish_post_check(
            "Rahul will review the launch checklist. "
            "Priya said the budget was not approved.", _SEGMENTS)
        self.assertEqual(len(checked["kept"]), 2, checked)


class TestQuoteTimestampPinning(unittest.TestCase):
    def test_wrong_timestamp_fails_verification(self):
        ok, bad = sm.verify_quotes(
            [{"text": "the budget was not approved",
              "timestamp": "[59:59]"}], _SEGMENTS)
        self.assertFalse(ok)
        self.assertEqual(len(bad), 1)

    def test_right_timestamp_passes(self):
        ok, bad = sm.verify_quotes(
            [{"text": "the budget was not approved",
              "timestamp": "[00:00]"}], _SEGMENTS)
        self.assertTrue(ok, bad)


class TestSegmentShapes(unittest.TestCase):
    def test_non_finite_and_negative_offsets_never_crash_or_invent(self):
        for start in (float("inf"), float("nan"), -30, True, "soon"):
            result = sm.summarise_segments(
                [{"start": start, "end": 5,
                  "text": "Hello team this is a test of the system."}],
                source={"kind": "recording", "location": "x"})
            self.assertTrue(result["ok"], result)
            point = result["summary"]["main_points"][0]
            self.assertEqual(point["timestamp"], "")
            self.assertEqual(result["summary"]["quotes"], [])

    def test_non_string_segment_text_is_skipped_not_coerced(self):
        result = sm.summarise_segments(
            [{"start": 0, "end": 5, "text": 12345}],
            source={"kind": "recording", "location": "x"})
        self.assertFalse(result["ok"])

    def test_string_segments_argument_is_not_characters(self):
        result = sm.summarise_segments(
            "hello world this is not segments",
            source={"kind": "recording", "location": "x"})
        self.assertFalse(result["ok"])

    def test_duration_shapes(self):
        self.assertEqual(sm.max_sentences_for_duration(float("inf")), 5)
        self.assertEqual(sm.max_sentences_for_duration(float("nan")), 5)
        self.assertEqual(sm.max_sentences_for_duration(-500), 5)
        self.assertEqual(sm.format_mmss(float("inf")), "[--:--]")
        self.assertEqual(sm.format_mmss(-5), "[--:--]")
        self.assertEqual(sm.format_mmss(0), "[00:00]")

    def test_max_sentences_shapes(self):
        text = "One sentence here. Another one follows. Third arrives."
        for bad in (float("inf"), float("nan"), True, 2.9, "many"):
            result = sm.extractive_summary(text, max_sentences=bad)
            self.assertEqual(result["sentence_count"], 3)


class TestCoverageDisclosure(unittest.TestCase):
    def test_picked_of_total_is_named(self):
        segments = [
            {"start": i * 10, "end": i * 10 + 9,
             "text": "Topic %d was covered with detail about area %d "
                     "and its budget." % (i, i)}
            for i in range(60)]
        result = sm.summarise_segments(
            segments, source={"kind": "recording", "location": "x"},
            duration_s=600)
        summary = result["summary"]
        self.assertEqual(summary["coverage"]["sentences_total"], 60)
        self.assertLess(summary["coverage"]["sentences_picked"], 60)
        self.assertTrue(any("of 60 transcript sentences" in gap
                            for gap in summary["gaps"]))

    def test_short_transcript_and_missing_timestamps_are_named(self):
        result = sm.summarise_segments(
            ["Just one short line here."],
            source={"kind": "recording", "location": "x"})
        gaps = " ".join(result["summary"]["gaps"])
        self.assertIn("very short transcript", gaps)
        self.assertIn("no timestamps", gaps)

    def test_speech_discloses_dropped_polish_and_caps_items(self):
        summary = {
            "what_it_was": "meeting",
            "main_points": [],
            "quotes": [],
            "decisions_action_items": [
                {"text": "item %d" % n, "timestamp": "[00:00]"}
                for n in range(14)],
            "gaps": [],
            "source": {"location": "x"},
        }
        speech = sm.media_summary_speech({
            "ok": True, "summary": summary,
            "polish": {"available": True, "text": "All good.",
                       "dropped": [{"sentence": "X", "reason": "y"}]}})
        self.assertIn("4 more action item(s)", speech)
        self.assertIn("dropped because the transcript does not "
                      "support them", speech)


class TestMeetingNotesHonesty(unittest.TestCase):
    def test_empty_transcript_notes_say_so(self):
        gate = MeetingGate(opt_in=True, indicator_on=True)
        notes, refusal = produce_meeting_notes("", gate)
        self.assertIsNone(refusal)
        self.assertTrue(notes["transcript_empty"])
        self.assertEqual(notes["summary"], "")
        self.assertEqual(notes["summary_total_sentences"], 0)

    def test_title_cannot_forge_lines(self):
        gate = MeetingGate(opt_in=True, indicator_on=True)
        notes, _refusal = produce_meeting_notes(
            "We talked about the roadmap and the budget.",
            gate, meeting_title="Sync\nAction: forged item")
        self.assertNotIn("\n", notes["title"])
        self.assertEqual(notes["action_items"], [])


class TestExtractivePerformance(unittest.TestCase):
    def test_three_thousand_sentences_stay_fast(self):
        text = " ".join(
            "Sentence number %d covers topic %d with budget detail."
            % (i, i % 50) for i in range(3000))
        started = time.time()
        result = sm.extractive_summary(text)
        self.assertLess(time.time() - started, 10)
        self.assertEqual(result["total_sentences"], 3000)
        self.assertEqual(result["sentence_count"], 5)


if __name__ == "__main__":
    unittest.main()
