"""F-F101: the derivation family map must cover every registered tool.

The map (r3f10_hunt49_work/family_map.json) is derived from this
tree's registry by r3f10_hunt49_work/family_map.py, and the census
(r3f_permstools_work/r3f_census.json) is derived from the map by
r3f_permstools_work/census_derive.py. The map was built before the Q6
tool landed and no derivation rule covered its handler module
(core.morning_briefing), so get_morning_briefing was absent from the
map and read family "???" in the census while the audit doc already
counted comms_calendar 28.

Lab-inventory guard: the map and census are code-lab artefacts that
describe this tree's registry, not shipped files. The tests read them
by path (overridable via VYUK_FAMILY_MAP_JSON / VYUK_CENSUS_JSON --
the prescratch fail-first run points them at the pre-fix copies) and
SKIP when the files are absent, so the shipped tree never fails for
want of a lab file. The audit doc (TOOLS_LOOPHOLES_AUDIT.md) lives in
this tree and is always read.
"""
import json
import os
import re
import unittest

from core.funnel.tools_registry import tools

MAP_PATH = os.environ.get(
    "VYUK_FAMILY_MAP_JSON",
    "/home/hatch/workspace/code-lab/r3f10_hunt49_work/family_map.json")
CENSUS_PATH = os.environ.get(
    "VYUK_CENSUS_JSON",
    "/home/hatch/workspace/code-lab/r3f_permstools_work/r3f_census.json")

KNOWN_FAMILIES = {
    "browser_web", "capture_vision", "clipboard_io", "comms_calendar",
    "creative_image", "desktop_control", "diagnostics_dev", "files",
    "info_lookup", "media_audio", "productivity", "system_apps",
    "travel", "utilities",
}


def _load_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _audit_counts():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    doc = open(os.path.join(root, "TOOLS_LOOPHOLES_AUDIT.md"),
               encoding="utf-8").read()
    return json.loads(
        re.search(r"<!-- AUDIT-COUNTS: (\{.*?\}) -->", doc).group(1))


def _artefacts_present():
    return os.path.exists(MAP_PATH) and os.path.exists(CENSUS_PATH)


@unittest.skipUnless(_artefacts_present(),
                     "family-map artefacts absent (lab-inventory guard)")
class TestFamilyMap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.names = sorted(d["name"] for d in tools.get_declarations())
        cls.fam_map = _load_json(MAP_PATH)
        cls.census = _load_json(CENSUS_PATH)
        cls.cen_by_name = {e["name"]: e for e in cls.census}

    def test_get_morning_briefing_is_comms_calendar(self):
        # F-F101: the filed tool reads its real family in both artefacts.
        self.assertEqual(self.fam_map.get("get_morning_briefing"),
                         "comms_calendar")
        self.assertEqual(
            self.cen_by_name["get_morning_briefing"]["family"],
            "comms_calendar")

    def test_no_tool_unmapped(self):
        # Whole-map pin: every registered tool has exactly one known
        # family in the map -- no absent key, no "???" placeholder.
        missing = [n for n in self.names if n not in self.fam_map]
        self.assertEqual(missing, [])
        unknown = {n: f for n, f in self.fam_map.items()
                   if f not in KNOWN_FAMILIES}
        self.assertEqual(unknown, {})
        self.assertEqual(set(self.fam_map), set(self.names))

    def test_family_totals_match_audit_counts(self):
        # The map's per-family totals are the audit doc's AUDIT-COUNTS.
        from collections import Counter
        totals = dict(sorted(Counter(self.fam_map.values()).items()))
        self.assertEqual(totals, _audit_counts())

    def test_census_agrees_with_map(self):
        # The census family column is the map, entry for entry.
        self.assertEqual(
            [e["name"] for e in self.census if e.get("family") == "???"],
            [])
        disagree = {e["name"]: (e.get("family"),
                                self.fam_map.get(e["name"]))
                    for e in self.census
                    if self.fam_map.get(e["name"]) != e.get("family")}
        self.assertEqual(disagree, {})

    def test_census_totals(self):
        # The fix moves one family cell; the census totals do not move.
        read_n = sum(1 for e in self.census if e.get("read"))
        self.assertEqual(len(self.census), 868)   # Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; INTENTIONAL Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; ; Stage 0 features batch 2 (Group E, 2026-11-22): 758 -> 762 — find_free_slots, snooze_email, cancel_calendar_event, reschedule_calendar_event added; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read) + save_email_draft (effectful confirm-gated); Wave 3 load-bearing fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 783/2174/389/394/175/219 — reflex_game (T2, effectful, 3 props); Wave 3 load-bearing fix-up (2026-12-05): census 783/2174/389/394/175/219 -> 784/2175/389/395/176/219 — phone_link_call (T3, effectful, 1 prop); Wave 3 load-bearing fix-up (2026-12-05): census 784/2175/389/395/176/219 -> 787/2177/390/397/178/219 — resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props); Wave 3 load-bearing fix-up (2026-12-05): census 787/2177/390/397/178/219 -> 789/2178/391/398/179/219 — list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(read_n, 386)  # INTENTIONAL; Stage 0 features batch 2 (Group E, 2026-11-22): 383 -> 384 — find_free_slots, snooze_email, cancel_calendar_event, reschedule_calendar_event added; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 14 (14a, 2026-12-05): LEFT at 386 on purpose — this pin reads the code-lab artefact (r3f_census.json), not the live registry; live read is 389 (get_email_triage is a read) and the artefact pin was already stale vs live (386 vs 388) since Build Phase 3. Do NOT hand-edit to 389 without regenerating the artefact via census_derive.py.
        self.assertEqual(len(self.census) - read_n, 386)  # INTENTIONAL; Stage 0 features batch 2 (Group E, 2026-11-22): 375 -> 378 — find_free_slots, snooze_email, cancel_calendar_event, reschedule_calendar_event added; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 14 (14a, 2026-12-05): LEFT at 386 on purpose — same artefact-staleness as read_n above (live effectful is 392); re-derive with the artefact, do not hand-edit.
        self.assertEqual(
            sum(1 for e in self.census if e.get("confirm_gated")), 180)  # Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7 (2026-12-04): confirm_gated 171 -> 172 — mic_control joins the confirm gate (free -> confirm); Phase 14 (14a, 2026-12-05): confirm_gated 172 -> 173 — save_email_draft joins the confirm gate.; Wave 3 load-bearing fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 783/2174/389/394/175/219 — reflex_game (T2, effectful, 3 props); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop)

    def test_sibling_still_comms_calendar(self):
        # Control: the fix moves one tool; its calendar siblings stay.
        self.assertEqual(self.fam_map.get("get_todays_schedule"),
                         "comms_calendar")
        self.assertEqual(
            self.cen_by_name["get_todays_schedule"]["family"],
            "comms_calendar")


if __name__ == "__main__":
    unittest.main()
