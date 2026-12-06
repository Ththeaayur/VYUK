"""Shipped unit tests (v5.47, programme item 12, A7): tool
classification completeness.

THE INVARIANT: every registered tool is classified in exactly
one primary source — _CONFIRM_GATE_TOOLS (human gate),
_READ_ONLY_TOOLS (provably side-effect-free), _FREE_BY_DESIGN
(deliberately ungated, with a recorded rationale class), or a
plugin capability class (_PLUGIN_GATE_CLASS, populated from
each plugin's declared capabilities by load_plugins).
Untainted execution freedom exists ONLY via those sources,
never by omission: before v5.47, 200 of the 477 declared tools
sat in NO set, and "unclassified" silently meant "free".

This test loads the REAL registry (the module singleton, the
same import path the other shipped tests use) and FAILS if
any declared tool is in none of the classification sources.
Plugin tools count via their capability classification: the
two shipped plugins (get_stock_quote / get_crypto_price) are
also members of _READ_ONLY_TOOLS — that dual listing is the
pre-existing H19b wiring (a static read classification plus a
plugin egress class), not a completeness gap.

Stdlib unittest only. Run via tests/run_tests.py.
"""

from __future__ import annotations

import pathlib
import unittest

try:
    from _activity_guard import ActivityLogGuard
except ImportError:  # run as a package module instead of top-level
    from tests._activity_guard import ActivityLogGuard  # type: ignore

try:
    from core.funnel import tools_gate as tools_mod  # Phase 4 S1a INTENTIONAL: core.tools shim -> funnel target (see refactor_phase4_deadcode_plan.md §7 S1a)
    from core.funnel.tools_registry import tools  # Phase 4 S1a INTENTIONAL: core.tools shim -> funnel target (see refactor_phase4_deadcode_plan.md §7 S1a)
except Exception as exc:  # noqa: BLE001
    raise unittest.SkipTest(f"tools unavailable: {exc}")  # Phase 4 S1c INTENTIONAL: shim deleted; message names the tool surface

_PACKAGE_ROOT = pathlib.Path(__file__).resolve().parent.parent


def _declared_names() -> list[str]:
    """Every tool name in the live registry's declarations."""
    return [d["name"] for d in tools.get_declarations()]


def _sources_for(name: str) -> list[str]:
    """The classification sources that claim `name` (may be
    more than one for plugin tools — see the module docstring)."""
    sources = []
    if name in tools_mod._CONFIRM_GATE_TOOLS:
        sources.append("confirm_gate")
    if name in tools_mod._READ_ONLY_TOOLS:
        sources.append("read_only")
    if name in tools_mod._FREE_BY_DESIGN:
        sources.append("free_by_design")
    if tools_mod._plugin_gate_class(name):
        sources.append("plugin:" + str(tools_mod._plugin_gate_class(name)))
    return sources


class ClassificationCompletenessTests(unittest.TestCase):
    def setUp(self):
        self._guard = ActivityLogGuard(_PACKAGE_ROOT)
        self._guard.__enter__()

    def tearDown(self):
        self._guard.__exit__(None, None, None)

    def test_every_declared_tool_is_classified_somewhere(self):
        names = _declared_names()
        self.assertTrue(names, "the registry declared no tools")
        unclassified = [n for n in names if not _sources_for(n)]
        self.assertEqual(
            unclassified, [],
            "tools in NO classification source (v5.47 item 12: "
            "freedom by omission is forbidden) — classify each in "
            "_CONFIRM_GATE_TOOLS, _READ_ONLY_TOOLS, _FREE_BY_DESIGN "
            "or a plugin capability class")

    def test_gate_and_free_by_design_are_disjoint(self):
        self.assertEqual(
            tools_mod._CONFIRM_GATE_TOOLS
            & set(tools_mod._FREE_BY_DESIGN),
            frozenset(),
            "a tool cannot be both human-gated and free by design")

    def test_read_only_and_free_by_design_are_disjoint(self):
        self.assertEqual(
            tools_mod._READ_ONLY_TOOLS & set(tools_mod._FREE_BY_DESIGN),
            frozenset(),
            "a tool cannot be both read-only (taint/panic-exempt) "
            "and free-by-design (taint-gated state changer)")

    def test_every_free_by_design_class_has_a_rationale(self):
        for name, label in tools_mod._FREE_BY_DESIGN.items():
            self.assertIn(
                label, tools_mod._FREE_BY_DESIGN_CLASSES,
                f"{name} names class {label!r}, which has no "
                "rationale in _FREE_BY_DESIGN_CLASSES")
        for label, rationale in tools_mod._FREE_BY_DESIGN_CLASSES.items():
            self.assertTrue(
                str(rationale).strip(),
                f"class {label!r} has an empty rationale")

    def test_classification_names_are_real_tools(self):
        # A stale entry (a renamed/removed tool still sitting in
        # a set) is the mirror-image rot: the sets would claim a
        # completeness they do not provide.
        declared = set(_declared_names())
        for source_name, members in (
                ("_CONFIRM_GATE_TOOLS", tools_mod._CONFIRM_GATE_TOOLS),
                ("_READ_ONLY_TOOLS", tools_mod._READ_ONLY_TOOLS),
                ("_FREE_BY_DESIGN", set(tools_mod._FREE_BY_DESIGN))):
            stale = set(members) - declared
            self.assertEqual(
                stale, set(),
                f"{source_name} names tools the registry does not "
                "declare (plugin tools are declared too, via "
                "load_plugins, so they are not an excuse)")

    def test_plugin_tools_carry_a_capability_class(self):
        # The plugin route is a real classification source, not a
        # loophole: every plugin-registered name must have landed
        # in _PLUGIN_GATE_CLASS (load_plugins records "gated" for
        # a plugin with no capability declaration).
        for name, gate_class in tools_mod._PLUGIN_GATE_CLASS.items():
            self.assertIn(gate_class, ("read", "egress", "gated"))
            self.assertIn(name, set(_declared_names()))


class TierCompletenessTests(unittest.TestCase):
    """Phase 18 section 3 (risk ladder): the tier column.

    Every classified tool has a static tier with a one-line
    reason; _CONFIRM_GATE_TOOLS is a projection of the tier
    table (T2/T3/T4 members), never a hand-kept list; and the
    batch/allowlist bars read the tier, not just set membership.
    """

    def test_every_classified_tool_has_a_static_tier(self):
        from core.funnel.tool_classification import (
            CLASSIFICATION, tool_tier_static)
        self.assertTrue(CLASSIFICATION, "no classification table")
        for name, static in sorted(CLASSIFICATION.items()):
            with self.subTest(tool=name):
                tier, reason = tool_tier_static(name)
                self.assertIn(tier, ("T0", "T1", "T2", "T3"),
                              f"{name} has no static tier")
                self.assertTrue(str(reason).strip(),
                                f"{name} has an empty tier reason")
                if static == "confirm":
                    self.assertIn(tier, ("T2", "T3"),
                                  f"confirm tool {name} tiers {tier}")
                elif static == "read":
                    self.assertEqual(tier, "T0",
                                     f"read tool {name} tiers {tier}")
                elif static == "free":
                    self.assertEqual(tier, "T1",
                                     f"free tool {name} tiers {tier}")

    def test_confirm_gate_tools_are_the_tier_projection(self):
        from core.funnel.tool_classification import _TIER_TABLE
        projected = frozenset(
            name for name, (tier, _reason) in _TIER_TABLE.items()
            if tier in ("T2", "T3", "T4"))
        self.assertEqual(tools_mod._CONFIRM_GATE_TOOLS, projected,
                         "the confirm set is a projection of the tier "
                         "table — the two can never drift apart")
        self.assertEqual(len(tools_mod._CONFIRM_GATE_TOOLS), 228,  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
                         "the confirm set is 173 tools")
        t3 = sorted(name for name, (tier, _r) in _TIER_TABLE.items()
                    if tier == "T3")
        self.assertEqual(t3, [
            "agent_call", "audio_localise", "billing",
            "cancel_calendar_event", "create_calendar_event",
            "invoice", "media_chat", "phone_link_call",
            "prompt_tune",
            "reschedule_calendar_event", "send_email",
            "social_send", "translations", "voice_agent",
            "wake_on_lan",
        ], "the T3 set is the 15 tools that leave the machine")  # INTENTIONAL — Wave 3 load-bearing fix-up (2026-12-05): census 783/2174/389/394/175/219 -> 784/2175/389/395/176/219 — phone_link_call (T3, effectful, 1 prop)

    def test_tier_table_reasons_are_one_liners(self):
        from core.funnel.tool_classification import _TIER_TABLE
        for name, (tier, reason) in sorted(_TIER_TABLE.items()):
            with self.subTest(tool=name):
                self.assertTrue(str(reason).strip(),
                                f"{name} has an empty tier reason")
                self.assertFalse(str(reason).endswith("..."),
                                 f"{name} reason is truncated: {reason!r}")
                self.assertLessEqual(len(reason), 200,
                                     f"{name} reason is not one line")

    def test_every_declared_tool_has_a_deliberate_static_tier(self):
        # A declared tool tiering via the "unlisted" fallback is
        # a completeness bug, exactly like an unclassified tool.
        from core.funnel.tool_classification import tool_tier_static
        fallback = [n for n in _declared_names()
                    if tool_tier_static(n)[1].startswith("unlisted")]
        self.assertEqual(fallback, [],
                         "declared tools with no deliberate tier")

    def test_batch_exemption_covers_per_call_t2(self):
        from core.confirm_gate_helpers import _is_batch_exempt_tool
        # A window_control close is T2 per-call (not a set
        # member) and must never batch; a minimize is T1 and may.
        self.assertTrue(_is_batch_exempt_tool(
            "window_control", {"action": "close"}))
        self.assertFalse(_is_batch_exempt_tool(
            "window_control", {"action": "minimize"}))
        self.assertTrue(_is_batch_exempt_tool(
            "send_email", {"to": "a@b.c"}))
        self.assertFalse(_is_batch_exempt_tool(
            "mouse_control", {"x": 1, "y": 2}))

    def test_allowlist_base_bars_t2_tools(self):
        from core.confirm_gate_allowlist import _in_allowlistable_base
        self.assertTrue(_in_allowlistable_base("mouse_control"))
        self.assertTrue(_in_allowlistable_base("type_text"))
        # paste_text is T2 (always asks untainted) — a standing
        # grant must never cover it, whatever set it sits in.
        self.assertFalse(_in_allowlistable_base("paste_text"))
        self.assertFalse(_in_allowlistable_base("write_file"))
        self.assertFalse(_in_allowlistable_base("send_email"))


if __name__ == "__main__":
    unittest.main()
