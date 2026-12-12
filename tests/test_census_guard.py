"""The census guard: the live registry measured against
tests/_census.py, the one place census numbers are pinned.

When this fails, a tool, parameter, classification, resident
promotion or offered description moved. Measure the new census,
update tests/_census.py, and update the generated classification
snapshot and evidence table in the same change. Do not copy the
new numbers into other tests as literals.
"""

import collections
import json
import unittest
from pathlib import Path

try:
    from _census import (
        ASSISTANT_OFFERED_COUNT,
        ASSISTANT_PAYLOAD_BYTES,
        CLOSED_SCHEMA_COUNT,
        CONFIRM_COUNT,
        CORE_RESIDENT_COUNT,
        DESKTOP_OFFERED_COUNT,
        DESKTOP_PAYLOAD_BYTES,
        DESKTOP_RESIDENT_COUNT,
        EFFECTFUL_COUNT,
        FREE_COUNT,
        FULL_OFFERED_COUNT,
        FULL_PAYLOAD_BYTES,
        GROUPED_COUNT,
        PARAM_COUNT,
        READ_COUNT,
        ROUTER_COUNT,
        TOOL_COUNT,
    )
except ImportError:
    from tests._census import (
        ASSISTANT_OFFERED_COUNT,
        ASSISTANT_PAYLOAD_BYTES,
        CLOSED_SCHEMA_COUNT,
        CONFIRM_COUNT,
        CORE_RESIDENT_COUNT,
        DESKTOP_OFFERED_COUNT,
        DESKTOP_PAYLOAD_BYTES,
        DESKTOP_RESIDENT_COUNT,
        EFFECTFUL_COUNT,
        FREE_COUNT,
        FULL_OFFERED_COUNT,
        FULL_PAYLOAD_BYTES,
        GROUPED_COUNT,
        PARAM_COUNT,
        READ_COUNT,
        ROUTER_COUNT,
        TOOL_COUNT,
    )

ROOT = Path(__file__).resolve().parent.parent


class CensusGuardTests(unittest.TestCase):
    def test_live_census_matches_the_one_pin(self):
        from core.catalogue_groups_data import GROUP_MEMBERS
        from core.funnel import tool_profiles as profiles
        from core.funnel.tool_classification import classify
        from core.funnel.tool_profiles import DESKTOP_TOOL_PRIORITY
        from core.funnel.toolbox import CORE_TOOL_PRIORITY
        from core.funnel.tools_registry import tools

        decls = tools.get_declarations()
        self.assertEqual(len(decls), TOOL_COUNT)
        self.assertEqual(
            sum(len(d.get("parameters", {}).get("properties", {}))
                for d in decls),
            PARAM_COUNT)
        partition = collections.Counter(
            classify(d["name"]) for d in decls)
        self.assertEqual(partition["read"], READ_COUNT)
        self.assertEqual(partition["free"], FREE_COUNT)
        self.assertEqual(partition["confirm"], CONFIRM_COUNT)
        self.assertEqual(
            partition["free"] + partition["confirm"],
            EFFECTFUL_COUNT)
        self.assertEqual(
            sum(len(m) for m in GROUP_MEMBERS.values()),
            GROUPED_COUNT)
        self.assertEqual(
            sum(1 for d in decls
                if d.get("parameters", {}).get(
                    "additionalProperties") is False),
            CLOSED_SCHEMA_COUNT)
        self.assertEqual(len(CORE_TOOL_PRIORITY),
                         CORE_RESIDENT_COUNT)
        self.assertEqual(len(DESKTOP_TOOL_PRIORITY),
                         DESKTOP_RESIDENT_COUNT)
        self.assertEqual(
            len(profiles.resident_names_for_profile("desktop")),
            DESKTOP_RESIDENT_COUNT)
        for profile, offered, payload in (
                ("assistant", ASSISTANT_OFFERED_COUNT,
                 ASSISTANT_PAYLOAD_BYTES),
                ("full", FULL_OFFERED_COUNT, FULL_PAYLOAD_BYTES),
                ("desktop", DESKTOP_OFFERED_COUNT,
                 DESKTOP_PAYLOAD_BYTES)):
            decls_offered = profiles.profile_declarations(
                tools, profile)
            self.assertEqual(len(decls_offered), offered, profile)
            self.assertEqual(
                tools.gemini_payload_size(decls_offered), payload,
                profile)
        routers = [d for d in profiles.profile_declarations(
            tools, "desktop")
            if d["name"].startswith("route_")]
        self.assertEqual(len(routers), ROUTER_COUNT)

    def test_generated_tables_cover_every_tool(self):
        from core.funnel.tools_registry import tools

        names = {d["name"] for d in tools.get_declarations()}
        snapshot = json.loads(
            (ROOT / "tests" / "_classification_snapshot.json")
            .read_text(encoding="utf-8"))
        evidence = json.loads(
            (ROOT / "tests" / "_classification_evidence.json")
            .read_text(encoding="utf-8"))
        self.assertEqual(set(snapshot), names)
        self.assertEqual(set(evidence), names)
        self.assertEqual(len(snapshot), TOOL_COUNT)
        self.assertEqual(len(evidence), TOOL_COUNT)


if __name__ == "__main__":
    unittest.main()
