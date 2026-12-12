"""Regression tests for the desktop-profile tool crack (run #35,
Bug 2, 2026-12-09).

THE CRACK: the Gemini Live session on the default "desktop" profile
only offers the tools on DESKTOP_TOOL_PRIORITY (plus the domain
routers, plus use_toolbox). The domain routers partition exactly
the NON-core tools — no CORE_TOOL_PRIORITY tool is ever in a router
(see core/brain/domain_routers.py, pinned in
tests/test_domain_routers.py). So a tool that is in
CORE_TOOL_PRIORITY but in neither DESKTOP_TOOL_PRIORITY nor any
router is invisible to the model on the default profile: a by-name
demand for it ("do an internet search for AI news" -> web_search)
is answered in words and the tool never runs. The local brain and
API-key paths do not have this crack; only Live on desktop.

FULL CLOSE (2026-12-09, coordinator): the batch closes the whole
crack, not just the ten — the remaining 24 assistant-core tools
(volume, brightness, lock, power, system info, plans/routines,
memory, network, misc) are resident on desktop too, so the tests
below pin the FULL invariant: every CORE_TOOL_PRIORITY tool is in
DESKTOP_TOOL_PRIORITY or in a domain router on the desktop profile.

Stdlib unittest only. Run via tests/run_tests.py.
"""

from __future__ import annotations
try:
    from _census import DESKTOP_RESIDENT_COUNT
except ImportError:
    from tests._census import DESKTOP_RESIDENT_COUNT

import unittest

from core.brain.domain_routers import domain_router_membership
from core.funnel.tool_profiles import (
    DESKTOP_TOOL_PRIORITY,
    profile_declarations,
)
from core.funnel.toolbox_tokens import CORE_TOOL_PRIORITY
from core.funnel.tools_registry import tools

#: The ten assistant-core info tools Bug 2 (run #35) adds to the
#: desktop profile: web/info, mail, calendar/reminder, clock, speech.
BUG2_TOOLS: tuple[str, ...] = (
    "web_search", "get_weather", "get_unread_email", "search_email",
    "set_reminder", "get_todays_schedule", "get_upcoming_events",
    "get_email_triage", "world_clock", "speak_text",
)

#: The full crack set: the ten above plus the remaining 24
#: assistant-core tools closed in the same batch.
CRACK_TOOLS: tuple[str, ...] = BUG2_TOOLS + (
    "adjust_volume", "battery_info", "create_plan",
    "date_calculator", "focus_session", "get_activity_log",
    "get_system_info", "keep_awake", "list_plans",
    "list_routines", "lock_screen", "media_control",
    "network_control", "notify_user", "power_control",
    "public_ip", "recall_day", "remember_today",
    "set_brightness", "set_focus_assist", "set_volume_level",
    "speed_test", "unit_convert", "wifi_info",
)


class TestToolProfileCrackBug2(unittest.TestCase):
    def test_bug2_tools_are_core_and_registered(self):
        """Guard: every Bug 2 name is a real registered tool that
        lives in the assistant core set — so the coverage tests
        below cannot pass vacuously and a typo cannot hide as a
        missing tool."""
        registered = {d["name"] for d in tools.get_declarations()}
        for tool in BUG2_TOOLS:
            with self.subTest(tool=tool):
                self.assertIn(tool, CORE_TOOL_PRIORITY, tool)
                self.assertIn(tool, registered, tool)

    def test_bug2_tools_covered_on_desktop_profile(self):
        """No Bug 2 tool in the crack: each one is resident on the
        desktop profile (DESKTOP_TOOL_PRIORITY) or offered through
        a domain router. Core tools are excluded from routers by
        construction, so in practice this means resident — but the
        check is written as the stated invariant (resident OR
        routed), with a control proving the router half is live."""
        membership = domain_router_membership(tools)
        routed = {name for members in membership.values()
                  for name in members}
        # Control: the router half of the check is not dead code —
        # a registered non-core tool really is routed.
        self.assertIn("roll_dice", routed)
        self.assertNotIn("roll_dice", CORE_TOOL_PRIORITY)
        for tool in CRACK_TOOLS:
            with self.subTest(tool=tool):
                self.assertTrue(
                    tool in DESKTOP_TOOL_PRIORITY or tool in routed,
                    f"{tool} is in neither DESKTOP_TOOL_PRIORITY "
                    "nor any domain router on the desktop profile")

    def test_no_core_tool_in_the_crack(self):
        """THE FULL INVARIANT (run #35 Bug 2, full close): every
        tool in CORE_TOOL_PRIORITY is in DESKTOP_TOOL_PRIORITY or
        in a domain router on the desktop profile. A core tool in
        neither is invisible to the model on the default profile
        — the exact failure Bug 2 fixed — so this test must fail
        if any core tool ever falls in the crack again."""
        membership = domain_router_membership(tools)
        routed = {name for members in membership.values()
                  for name in members}
        for tool in CORE_TOOL_PRIORITY:
            with self.subTest(tool=tool):
                self.assertTrue(
                    tool in DESKTOP_TOOL_PRIORITY or tool in routed,
                    f"core tool {tool} is in neither "
                    "DESKTOP_TOOL_PRIORITY nor any domain router")

    def test_bug2_tools_are_direct_desktop_declarations(self):
        """The behaviour that matters: each crack tool appears by
        name in the desktop profile's offered declarations — the
        surface the Live session actually flies — so a by-name
        demand reaches the model as a callable tool, not words."""
        offered = {d["name"]
                   for d in profile_declarations(tools, "desktop")}
        for tool in CRACK_TOOLS:
            with self.subTest(tool=tool):
                self.assertIn(tool, offered, tool)

    def test_desktop_resident_count_is_101(self):
        # Run #35 Bug 2 (2026-12-09): 64 -> 74 (the ten Bug 2
        # tools) -> 98 (the remaining 24 — full-crack close).
        self.assertEqual(len(DESKTOP_TOOL_PRIORITY), DESKTOP_RESIDENT_COUNT)


if __name__ == "__main__":
    unittest.main()
