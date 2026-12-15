from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock


class ContinuousDeleteDataTests(unittest.TestCase):
    def test_blank_data_dir_refuses_and_deletes_nothing(self):
        from core import firstopen_optin

        with tempfile.TemporaryDirectory() as tmp:
            sample = Path(tmp) / "sample.txt"
            sample.write_text("keep me", encoding="utf-8")
            keep_dir = Path(tmp) / "out"
            keep_dir.mkdir()
            previous = os.getcwd()
            os.chdir(tmp)
            try:
                for blank in ("", "   ", None):
                    result = firstopen_optin.delete_continuous_data(blank)
                    self.assertFalse(result["ok"], result)
                    self.assertEqual(result["deleted"], [])
                    self.assertIn("no data folder was named",
                                  result["reason"])
                    self.assertTrue(sample.exists())
            finally:
                os.chdir(previous)

    def test_named_folder_still_deletes_only_its_files(self):
        from core import firstopen_optin

        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "KeptData"
            folder.mkdir()
            (folder / "sample.txt").write_text("x", encoding="utf-8")
            sub = folder / "out"
            sub.mkdir()
            (sub / "nested.txt").write_text("y", encoding="utf-8")
            outside = Path(tmp) / "outside.txt"
            outside.write_text("z", encoding="utf-8")
            result = firstopen_optin.delete_continuous_data(str(folder))
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["deleted"], ["sample.txt"])
            self.assertEqual(result["left_alone"], ["out"])
            self.assertFalse((folder / "sample.txt").exists())
            self.assertTrue((sub / "nested.txt").exists())
            self.assertTrue(outside.exists())


class ExploreAppTests(unittest.TestCase):
    def test_production_explore_reads_import(self):
        from core import phase17_tools

        saved = dict(phase17_tools._PHASE17_INJECT)
        phase17_tools._PHASE17_INJECT.pop("explore", None)
        try:
            reads = phase17_tools._explore_reads()
        finally:
            phase17_tools._PHASE17_INJECT.clear()
            phase17_tools._PHASE17_INJECT.update(saved)
        self.assertTrue(callable(reads["foreground_fn"]))
        self.assertTrue(callable(reads["explore_fn"]))

    def test_handler_refuses_honestly_with_no_foreground(self):
        from core import phase17_tools

        saved = dict(phase17_tools._PHASE17_INJECT)
        phase17_tools._PHASE17_INJECT["explore"] = {
            "foreground_fn": lambda: {},
            "explore_fn": lambda fg, task: {"ok": True},
        }
        try:
            result = json.loads(phase17_tools.explore_app_handler(
                "sample", app="notepad"))
        finally:
            phase17_tools._PHASE17_INJECT.clear()
            phase17_tools._PHASE17_INJECT.update(saved)
        self.assertFalse(result["ok"])
        self.assertIn("no window is in front", result["message"])
        self.assertNotIn("relative import", result["message"])


class NotesTests(unittest.TestCase):
    def test_matcher_preserves_folder_case(self):
        from core import study_wiring

        self.assertEqual(
            study_wiring.matches_study_question(
                "study my notes from /home/user/Documents/Work"),
            ("ingest", "/home/user/Documents/Work"))
        self.assertEqual(
            study_wiring.matches_study_question(
                "Study My Notes From C:\\Users\\Aayur\\Documents"),
            ("ingest", "C:\\Users\\Aayur\\Documents"))

    def test_use_my_notes_passes_folder_case_through(self):
        from core import study_wiring, wave4e_voice_tools

        seen = {}

        class FakeBuddy:
            def ingest(self, folder):
                seen["folder"] = folder
                return {"ok": True, "folder": folder,
                        "files": [{"file": folder + "/biology.txt"}],
                        "total_pages": 1, "skipped": []}

        with mock.patch.object(study_wiring, "get_study_buddy",
                               return_value=FakeBuddy()):
            result = wave4e_voice_tools.use_my_notes(
                "/home/user/Documents/Work")
        self.assertEqual(seen["folder"], "/home/user/Documents/Work")
        self.assertIn("/home/user/Documents/Work", result)
        self.assertNotIn("documents/work", result)

    def test_ask_my_notes_empty_question_prompts(self):
        from core import wave4e_voice_tools

        for blank in ("", "   ", None):
            result = wave4e_voice_tools.ask_my_notes(blank)
            self.assertTrue(result.strip())
            self.assertIn("Ask me a question about your notes", result)


class MyItineraryTests(unittest.TestCase):
    def test_text_without_itinerary_details_is_not_empty(self):
        from core import wave4f_voice_tools

        result = wave4f_voice_tools.my_itinerary(
            days=15, text="Hello world, this is a sandbox test.")
        self.assertTrue(result.strip())
        self.assertIn("could not find any itinerary details", result)

    def test_search_without_itinerary_details_is_not_empty(self):
        from core import google_services_gmail, wave4f_voice_tools

        with mock.patch.object(google_services_gmail, "search_email",
                               return_value="Hello world."):
            result = wave4f_voice_tools.my_itinerary(days=7)
        self.assertTrue(result.strip())
        self.assertIn("could not find any itinerary details", result)

    def test_real_itinerary_still_renders(self):
        from core import wave4f_voice_tools

        result = wave4f_voice_tools.my_itinerary(text=(
            "Passenger: Aayur Gattani\nFlight AI 101\n"
            "Date: 2026-12-20\nFrom: Delhi (DEL)\n"
            "To: Mumbai (BOM)\nPNR: ABC123\n"))
        self.assertIn("AI101", result)
        self.assertNotIn("ABC123", result)


class FunnelBase(unittest.TestCase):
    def setUp(self):
        from core import confirm_gate, injection
        from core.config import config as app_config
        from core.funnel import tools_gate as tools_mod

        self._confirm_gate = confirm_gate
        self._injection = injection
        self._tools_mod = tools_mod
        self._app_config = app_config
        injection.clear_taint(force=True)
        confirm_gate.clear_handler()
        tools_mod.revoke_screen_scope()
        self._orig_prov = tools_mod.session_provenance()
        tools_mod.set_session_provenance("user")
        self._orig_lock = getattr(app_config,
                                  "session_provenance_lock", False)
        app_config.session_provenance_lock = False

    def tearDown(self):
        self._confirm_gate.clear_handler()
        self._injection.clear_taint(force=True)
        self._tools_mod.revoke_screen_scope()
        self._tools_mod.set_session_provenance(self._orig_prov)
        self._app_config.session_provenance_lock = self._orig_lock

    def call(self, name, args):
        from core.funnel.tools_registry import tools

        self._confirm_gate.clear_handler()
        self._confirm_gate.register_handler(lambda n, s: True)
        try:
            return tools.execute(name, dict(args))
        finally:
            self._confirm_gate.clear_handler()

    def body(self, out):
        if not isinstance(out, dict):
            return str(out)
        value = out.get("result")
        if value is None:
            value = out.get("message", "")
        return str(value)


class OpenUrlTests(FunnelBase):
    def test_empty_and_hostless_urls_refuse_and_open_nothing(self):
        with mock.patch("webbrowser.open", return_value=True) as opened:
            for bad in ("", "   ", "https://", "http://",
                        "https:///path", "/path", "?q=1", "#top",
                        "https://?q=1"):
                out = self.call("open_url", {"url": bad})
                self.assertEqual(out.get("status"), "refused",
                                 (bad, out))
                self.assertIn("I can't open that", self.body(out))
                self.assertIn("Nothing was opened", self.body(out))
        opened.assert_not_called()

    def test_valid_urls_still_open(self):
        from core.funnel import tools_handlers_command_url as mod

        with mock.patch.object(mod, "_open_url_attachable",
                               return_value=False), \
                mock.patch("webbrowser.open",
                           return_value=True) as opened:
            out = self.call("open_url", {"url": "youtube.com"})
            self.assertEqual(out.get("status"), "success", str(out))
            self.assertIn("Opened https://youtube.com", self.body(out))
            out = self.call("open_url",
                            {"url": "https://example.com/page"})
            self.assertEqual(out.get("status"), "success", str(out))
            self.assertIn("Opened https://example.com/page",
                          self.body(out))
        self.assertEqual(opened.call_count, 2)


class TeachRecordSequenceTests(FunnelBase):
    def test_step_without_tool_names_required_fields(self):
        out = self.call("teach_record_sequence", {
            "name": "round5-bad-step",
            "steps": [{"sample": "value"}],
            "pattern": {"sample": "value"},
        })
        self.assertEqual(out.get("status"), "refused", str(out))
        body = self.body(out)
        self.assertIn("'tool' field", body)
        self.assertIn("'args'", body)
        self.assertIn("'verify'", body)
        self.assertNotIn("Couldn't record taught sequence "
                         "'round5-bad-step': 'tool'", body)
        listed = self.call("teach_list_sequences", {})
        self.assertNotIn("round5-bad-step", self.body(listed))

    def test_from_dict_validates_step_shape(self):
        from core.brain.teach import TaughtStep

        for bad in ({"sample": "value"}, {"tool": ""},
                    {"tool": "open_url", "args": "x"},
                    {"tool": "open_url", "verify": "x"},
                    "open_url"):
            with self.assertRaises(ValueError) as caught:
                TaughtStep.from_dict(bad)
            self.assertNotIsInstance(caught.exception, KeyError)
        step = TaughtStep.from_dict({"tool": "open_url"})
        self.assertEqual(step.tool, "open_url")
        self.assertEqual(step.args, {})
        self.assertEqual(step.verify, {"kind": "ok"})


if __name__ == "__main__":
    unittest.main()
