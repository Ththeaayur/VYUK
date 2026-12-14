from __future__ import annotations
try:
    from _census import DESKTOP_RESIDENT_COUNT
except ImportError:
    from tests._census import DESKTOP_RESIDENT_COUNT

import copy
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from core.funnel import toolbox_declarations, toolbox_findcall
from core.funnel.tool_classification import classify_call
from core.funnel.tool_profiles import (
    DESKTOP_TOOL_PRIORITY,
    assert_budget_headroom,
    profile_declarations,
)
from core.funnel.toolbox_tokens import NEGATIVE_PAIRS, keyword_scores
from core.funnel.tools_gate import _needs_confirmation
from core.funnel.tools_registry import ToolRegistry, tools
from core.voice.live_client_helpers import _offered_declarations


def top_tool(query):
    scores = keyword_scores(tools, query)
    order = {d["name"]: i for i, d in enumerate(tools.get_declarations())}
    ranked = sorted(scores, key=lambda n: (-scores[n], order.get(n, 0)))
    return ranked[0], scores[ranked[0]]


class TestRanking(unittest.TestCase):
    def test_audit_queries_rank_first(self):
        cases = {
            "screenshot the second monitor": "take_screenshot",
            "turn off the bedroom lights": "home_control",
            "draw me a picture": "create_art",
            "compose a song": "compose_song",
            "put a shortcut on the desktop": "create_shortcut",
            "send a whatsapp message": "social_send",
            "send a whatsapp message to mom": "social_send",
            "what is the weather today": "get_weather",
            "reply to that email": "send_email",
            "write a python script": "write_file",
            "schedule a meeting": "create_calendar_event",
            "transcribe my voice memo": "transcribe_audio",
            "create a spreadsheet": "write_spreadsheet",
            "create a spreadsheet for my budget": "write_spreadsheet",
            "make an app": "write_file",
            "build an app": "write_file",
            "make a game": "write_file",
            "make a small and simple game and play it in front "
            "of me": "write_file",
            "translate this text to hindi": "translations",
            "translate hello to spanish": "translations",
            "translation of this sentence": "translations",
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(top_tool(query)[0], expected)

    def test_guard_queries_still_rank_first(self):
        cases = {
            "play music": "play_music",
            "move that meeting": "reschedule_calendar_event",
            "cancel that meeting": "cancel_calendar_event",
            "create a file": "file_control",
            "turn off the pc": "power_control",
            "what needs a reply": "get_email_triage",
            "play my voice memo": "voice_memos",
            "make a plan": "create_plan",
            "make an appointment": "create_calendar_event",
            "open chrome": "launch_application",
            "play minesweeper": "play_game",
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(top_tool(query)[0], expected)

    def test_monitor_entry_no_longer_forbids_screenshot(self):
        entry = next(e for e in NEGATIVE_PAIRS
                     if e["id"] == "monitor-capture-vs-screenshot")
        self.assertNotIn("take_screenshot", entry["forbidden"])
        self.assertIn("screenshot_region", entry["forbidden"])


class TestLightsAbstention(unittest.TestCase):
    def test_no_hub_gives_setup_wording(self):
        with mock.patch.object(toolbox_declarations, "_hub_configured",
                               return_value=False):
            message = toolbox_declarations._unsupported_task_message(
                "turn off the bedroom lights")
        self.assertIsNotNone(message)
        self.assertIn("Settings", message)
        self.assertNotIn("No hub is configured", message)

    def test_configured_hub_does_not_abstain(self):
        with mock.patch.object(toolbox_declarations, "_hub_configured",
                               return_value=True):
            message = toolbox_declarations._unsupported_task_message(
                "turn off the bedroom lights")
        self.assertIsNone(message)


class TestCompositionWording(unittest.TestCase):
    def test_powerpoint_names_composition_and_limit(self):
        message = toolbox_declarations._unsupported_task_message(
            "make a powerpoint presentation")
        self.assertIn("python-pptx", message)
        self.assertIn("write_file", message)
        self.assertIn("run_command", message)
        self.assertIn("ships in the installer", message)
        self.assertNotIn("not yet in a shipped build", message)
        self.assertNotIn("No tool in the catalogue creates", message)

    def test_docx_conversion_stays_honest(self):
        message = toolbox_declarations._unsupported_task_message(
            "convert this docx to pdf")
        self.assertIn("no python-docx", message)
        self.assertIn("python-pptx or openpyxl", message)


class TestFindLabels(unittest.TestCase):
    def test_desktop_resident_labelled_direct(self):
        with mock.patch.dict("os.environ", {"TOOL_PROFILE": "desktop"}):
            out = toolbox_findcall._find(tools, "write_spreadsheet")
        self.assertIn("write_spreadsheet", out)
        self.assertIn("call it directly", out)

    def test_promoted_tools_are_desktop_resident(self):
        for name in ("create_art", "compose_song", "create_shortcut",
                     "social_send", "send_email", "home_control",
                     "transcribe_audio"):
            self.assertIn(name, DESKTOP_TOOL_PRIORITY, name)
        self.assertEqual(len(DESKTOP_TOOL_PRIORITY), DESKTOP_RESIDENT_COUNT)


class TestToolboxGate(unittest.TestCase):
    def test_find_and_describe_are_reads(self):
        for action in ("find", "describe"):
            verdict = classify_call("use_toolbox", {"action": action})
            self.assertTrue(verdict.is_read, action)
            self.assertFalse(verdict.needs_confirmation, action)
            self.assertFalse(
                _needs_confirmation("use_toolbox", {"action": action}))

    def test_call_dispatcher_not_gated(self):
        verdict = classify_call("use_toolbox", {"action": "call"})
        self.assertFalse(verdict.is_read)
        self.assertFalse(verdict.needs_confirmation)
        self.assertFalse(
            _needs_confirmation("use_toolbox", {"action": "call"}))

    def test_unknown_action_still_gates(self):
        verdict = classify_call("use_toolbox", {"action": "bogus"})
        self.assertTrue(verdict.needs_confirmation)

    def test_effectful_inner_tool_still_gates(self):
        self.assertTrue(_needs_confirmation("send_email", {}))


class TestBudgetFitter(unittest.TestCase):
    def test_routers_never_capped(self):
        decls = copy.deepcopy(profile_declarations(tools, "desktop"))
        router_before = {d["name"]: d["description"] for d in decls
                         if d["name"].startswith("route_")}
        largest = sorted(tools.get_declarations(),
                         key=lambda d: -len(json.dumps(d)))[:11]
        decls = decls + copy.deepcopy(largest)
        self.assertGreater(tools.gemini_payload_size(decls), 240_000)
        ToolRegistry._gemini_fit_budget(decls)
        self.assertLessEqual(tools.gemini_payload_size(decls), 240_000)
        for decl in decls:
            if decl["name"].startswith("route_"):
                self.assertEqual(decl["description"],
                                 router_before[decl["name"]])

    def test_still_over_budget_raises_loudly(self):
        decls = [{"name": "route_huge", "description": "x" * 300_000}]
        with self.assertRaises(ValueError):
            ToolRegistry._gemini_fit_budget(decls)

    def test_no_routers_wording_is_honest(self):
        decls = [{"name": "big%d" % i, "description": "x" * 300_000}
                 for i in range(3000)]
        with self.assertRaises(ValueError) as caught:
            ToolRegistry._gemini_fit_budget(decls)
        self.assertNotIn("router declarations alone are 2 bytes",
                         str(caught.exception))
        self.assertNotIn("router declarations alone",
                         str(caught.exception))

    def test_headroom_alarm_raises_inside_band(self):
        decls = [{"name": "big", "description": "x" * 235_000}]
        with self.assertRaises(ValueError):
            assert_budget_headroom(tools, decls, "Test")

    def test_all_profiles_measured_and_fit(self):
        for profile in ("assistant", "desktop", "full"):
            decls = profile_declarations(tools, profile)
            self.assertLess(tools.gemini_payload_size(decls), 230_000,
                            profile)


class TestFallbackDegrades(unittest.TestCase):
    def test_desktop_failure_degrades_to_assistant(self):
        real = profile_declarations

        def flaky(registry, profile=None, **kwargs):
            if profile == "desktop":
                raise ValueError("desktop too big")
            return real(registry, profile, **kwargs)

        config = SimpleNamespace(tool_router=True,
                                 tool_profile="desktop")
        with mock.patch(
                "core.funnel.tool_profiles.profile_declarations",
                side_effect=flaky):
            decls, routed, label = _offered_declarations(tools, config)
        self.assertTrue(routed)
        self.assertIn("assistant", label)
        self.assertLess(len(decls), 120)

    def test_assistant_failure_degrades_to_core(self):
        config = SimpleNamespace(tool_router=True,
                                 tool_profile="assistant")
        with mock.patch(
                "core.funnel.tool_profiles.profile_declarations",
                side_effect=ValueError("assistant too big")):
            decls, routed, label = _offered_declarations(tools, config)
        self.assertTrue(routed)
        self.assertIn("core", label)
        names = [d["name"] for d in decls]
        self.assertIn("use_toolbox", names)
        self.assertFalse(any(n.startswith("route_") for n in names))


if __name__ == "__main__":
    unittest.main()
