"""Suite for the translations pack (R19-6, tolgee/tolgee-platform
inspiration).

Covers: the tool is registered (748 total, 15 properties, required
action, additionalProperties False); the licence marker accepts
EITHER state (PROPOSED or Parent-ruled — the parent flips it after
the worker's run); the census pins (748/382/366/162, params 2002,
grouped 746, closed 747, verified 300); the gate (translate is
confirm-gated, the rest free, unknown fails closed); the project /
key / translation flows (add/list/get/remove, missing, overwrites,
honest refusals); the import parsers (JSON flat + nested, PO with
msgctxt + multiline, XLIFF with namespace + target-language) and the
exporters (JSON / PO / XLIFF round-trips); machine translation with
a fake genai client (brain track Phase 1; source attribution via
source_hash, re-translate
skips, missing source text refused, not-signed-in refused); the store
(reads never create the file, the ledger verifies, tampering breaks
the chain); the bounds; no foreign imports (stdlib + tree config
only).
"""
try:
    from _census import CLOSED_SCHEMA_COUNT, CONFIRM_COUNT, GROUPED_COUNT, PARAM_COUNT, TOOL_COUNT
except ImportError:
    from tests._census import CLOSED_SCHEMA_COUNT, CONFIRM_COUNT, GROUPED_COUNT, PARAM_COUNT, TOOL_COUNT

import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

import core.prompt_tune as pt
import core.translations as tr
from core.funnel.tools_registry import tools as _tools

_HERE = os.path.dirname(os.path.abspath(__file__))
_TREE = os.path.dirname(_HERE)

FAKE_KEY = "fake-key-for-tests-only"


class _FakeResponse:
    def __init__(self, text):
        self.text = text


class _FakeModels:
    def __init__(self, owner):
        self._owner = owner

    def generate_content(self, model=None, contents=None, **kwargs):
        return self._owner._answer(contents)


class _FakeClient:
    """A fake Gemini client returning one fixed translation."""

    def __init__(self, text="Willkommen daheim"):
        self.text = text
        self.calls = []
        self.models = _FakeModels(self)

    def _answer(self, contents):
        self.calls.append(contents)
        return _FakeResponse(self.text)


class _TolgeeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tolgee_test_")
        self._old_data_dir = tr.DATA_DIR
        tr.DATA_DIR = self.tmp
        self.store = tr._TranslationsStore(
            path=os.path.join(self.tmp, "translations.sqlite3"))
        self._old_key = pt.config.api_key
        self._old_model = pt.config.model_name
        pt.config.api_key = FAKE_KEY
        pt.config.model_name = "fake-model"
        self.client = _FakeClient()
        # Brain track Phase 1: the LM calls resolve through
        # gemini_oauth.resolve_auth — fake a signed-in session.
        self._auth = mock.patch(
            "core.gemini_oauth.resolve_auth",
            return_value=("oauth", object()))
        self._auth.start()

    def tearDown(self):
        self._auth.stop()
        tr.DATA_DIR = self._old_data_dir
        pt.config.api_key = self._old_key
        pt.config.model_name = self._old_model
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _t(self, **kw):
        kw.setdefault("_store", self.store)
        kw.setdefault("_client_factory", lambda kind, value: self.client)
        return tr._handler(**kw)

    def _project(self, name="Demo", base="en"):
        out = self._t(action="project", kind="add", name=name,
                      base_language=base)
        self.assertEqual(out["status"], "ok", out)
        return out["project"]["id"]

    def _key(self, project, name, **kw):
        out = self._t(action="key", kind="add", project=project,
                      name=name, **kw)
        self.assertEqual(out["status"], "ok", out)
        return out["key"]["id"]

    def _set(self, project, key, lang, text):
        out = self._t(action="translation", kind="set", project=project,
                      key=key, language=lang, text=text)
        self.assertEqual(out["status"], "ok", out)


class TestRegistry(_TolgeeBase):
    def test_translations_registered(self):
        decls = _tools.get_declarations()
        names = [d["name"] for d in decls]
        self.assertEqual(len(decls), TOOL_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; R19-7 spoolman pack (2026-11-12): 748 -> 749; R19-8 djangocrm pack (2026-11-12): 749 -> 750; R19-10 vroom pack (2026-11-12): 750 -> 751; GAPS-7 connectors pack (2026-11-13): 751 -> 752; SOCIAL Phase 1 (2026-11-13): 752 -> 753; GAPS-8 scheduled-agents pack (2026-11-13): 753 -> 754; Click-anywhere (2026-11-14): 754 -> 755 — one new tool click_anywhere; field-check fix #32 (2026-11-18): 755 -> 756 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 756 -> 757 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 757 -> 758 — one new tool get_morning_briefing; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930
        self.assertEqual(len(set(names)), TOOL_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; R19-7 spoolman pack (2026-11-12): 748 -> 749; R19-8 djangocrm pack (2026-11-12): 749 -> 750; R19-10 vroom pack (2026-11-12): 750 -> 751; GAPS-7 connectors pack (2026-11-13): 751 -> 752; SOCIAL Phase 1 (2026-11-13): 752 -> 753; GAPS-8 scheduled-agents pack (2026-11-13): 753 -> 754; Click-anywhere (2026-11-14): 754 -> 755 — one new tool click_anywhere; field-check fix #32 (2026-11-18): 755 -> 756 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 756 -> 757 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 757 -> 758 — one new tool get_morning_briefing; Stage 0 features batch 2 (Group E, 2026-11-22): 758 -> 762 — find_free_slots, snooze_email, cancel_calendar_event, reschedule_calendar_event added; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        self.assertIn("translations", names)
        self.assertEqual(names.count("translations"), 1)

    def test_translations_declaration(self):
        decls = _tools.get_declarations()
        t = [d for d in decls if d["name"] == "translations"][0]
        self.assertEqual(len(t["parameters"]["properties"]), 15)
        self.assertEqual(t["parameters"]["required"], ["action"])
        self.assertIs(t["parameters"]["additionalProperties"], False)

    def test_params_total(self):
        decls = _tools.get_declarations()
        total = sum(len(d["parameters"]["properties"]) for d in decls)
        self.assertEqual(total, PARAM_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 2348 -> 2351 — 3 new props (provider on get_spend_meter, test_provider_key, delete_api_key); Wave 2 wiring fix (2026-12-06): 2337 -> 2348 — stop_goal (1 prop; re-bases the stale 2337 pin, live was 2347 at the 421f0a9 merge); R19-7 spoolman pack (2026-11-12): 2002 -> 2024 — filament adds 22 properties; R19-8 djangocrm pack (2026-11-12): 2024 -> 2045 — deals adds 21 properties; R19-10 vroom pack (2026-11-12): 2045 -> 2053 — vehicle_routes adds 8 properties; GAPS-7 connectors pack (2026-11-13): 2053 -> 2055 — sync_updates adds 2 properties; SOCIAL Phase 1 (2026-11-13): 2055 -> 2060 — social_send adds 5 properties; GAPS-8 scheduled-agents pack (2026-11-13): 2060 -> 2063 — scheduled_agents adds 3 properties; GAPS-20 loopback-meeting pack (2026-11-13): 2063 -> 2064 — start_meeting gains system_audio; Click-anywhere (2026-11-14): 2064 -> 2073 — click_anywhere's 9 properties; RET-2 (2026-11-15): 2073 -> 2076 — scheduled_agents gains 3 properties (name, steps, schedule); Voice-control batch (2026-11-16): 2076 -> 2077 — click_anywhere gains confirm (C4 ask resolver); field-check fix #32 (2026-11-18): 2077 -> 2078 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 2078 -> 2079 — one new tool run_plan; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 2351 -> 2461; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3

    def test_closed_total(self):
        decls = _tools.get_declarations()
        closed = sum(1 for d in decls
                     if d["parameters"].get("additionalProperties")
                     is False)
        self.assertEqual(closed, CLOSED_SCHEMA_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 862 -> 867 — 5 new tools, all closed schemas; Wave 2 wiring fix (2026-12-06): 861 -> 862 — stop_goal; R19-7 spoolman pack (2026-11-12): 747 -> 748 — filament added (additionalProperties False by the registry default, so the new tool is closed); R19-8 djangocrm pack (2026-11-12): 748 -> 749 — deals added (additionalProperties False by the registry default, so the new tool is closed); R19-10 vroom pack (2026-11-12): 749 -> 750 — vehicle_routes added (additionalProperties False by the registry default, so the new tool is closed); GAPS-7 connectors pack (2026-11-13): 750 -> 751 — sync_updates added (additionalProperties False by the registry default, so the new tool is closed); SOCIAL Phase 1 (2026-11-13): 751 -> 752 — social_send added (additionalProperties False by the registry default, so the new tool is closed); GAPS-8 scheduled-agents pack (2026-11-13): 752 -> 753 — scheduled_agents added (additionalProperties False by the registry default, so the new tool is closed); Click-anywhere (2026-11-14): 753 -> 754 — click_anywhere's schema is closed; field-check fix #32 (2026-11-18): 754 -> 755 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 755 -> 756 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 756 -> 757 — one new tool get_morning_briefing; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 867 -> 929

    def test_grouped_total(self):
        from core.catalogue_snapshot import GROUP_MEMBERS
        grouped = sum(len(m) for m in GROUP_MEMBERS.values())
        self.assertEqual(grouped, GROUPED_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; R19-7 spoolman pack (2026-11-12): 746 -> 747 — filament grouped in Everyday skills; R19-8 djangocrm pack (2026-11-12): 747 -> 748 — deals grouped in Everyday skills; R19-10 vroom pack (2026-11-12): 748 -> 749 — vehicle_routes grouped in Everyday skills; GAPS-7 connectors pack (2026-11-13): 749 -> 750 — sync_updates grouped in Your world; SOCIAL Phase 1 (2026-11-13): 750 -> 751 — social_send grouped in Your world; GAPS-8 scheduled-agents pack (2026-11-13): 751 -> 752 — scheduled_agents grouped in Your world; field-check fix #32 (2026-11-18): 752 -> 753 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 753 -> 754 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 754 -> 755 — one new tool get_morning_briefing; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; UI Phase 2 (2026-11-25): grouped 769 -> 772 — click_anywhere + 2 plugin tools join the catalogue; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930

    def test_licence_marker_either_state(self):
        """The licence test accepts EITHER marker state (the parent
        flips it after the worker's run)."""
        path = os.path.join(_TREE, "core", "translations.py")
        text = open(path, encoding="utf-8").read()
        self.assertTrue(
            "PROPOSED — parent rules" in text
            or "Parent-ruled (licence, 2026-11-12)" in text,
            "the licence marker must be PROPOSED or Parent-ruled")
        self.assertIn("Apache License 2.0", text)
        self.assertIn("Tolgee EE License", text)
        self.assertIn("NON-COMMERCIAL", text)
        self.assertIn("EXCLUDED", text)
        self.assertIn("no ee/ code", text)
        self.assertIn("Nothing is adopted", text)


class TestGate(_TolgeeBase):
    def test_translate_is_confirm_gated(self):
        from core.funnel.tools_gate import _needs_confirmation
        self.assertTrue(_needs_confirmation(
            "translations", {"action": "translate"}))

    def test_local_actions_and_reads_are_free(self):
        from core.funnel.tools_gate import _needs_confirmation as _gate_nc
        from tests._gate_state import unproven_session, user_started_session
        with unproven_session():
            self.assertTrue(_gate_nc('translations', {'action': 'project'}))
        with user_started_session():
            from core.funnel.tools_gate import _needs_confirmation
            for action in ("project", "key", "translation", "import",
                           "export", "status", "events"):
                self.assertFalse(_needs_confirmation(
                    "translations", {"action": action}), action)

    def test_unknown_action_gates_fail_closed(self):
        from core.funnel.tools_gate import _needs_confirmation
        self.assertTrue(_needs_confirmation(
            "translations", {"action": "explode"}))
        self.assertTrue(_needs_confirmation("translations", {}))

    def test_translations_in_confirm_set(self):
        from core.funnel.tools_gate_confirm import _CONFIRM_GATE_TOOLS
        self.assertIn("translations", _CONFIRM_GATE_TOOLS)
        self.assertEqual(len(_CONFIRM_GATE_TOOLS), CONFIRM_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 228 -> 230 — delete_api_key (T3) + disconnect_google (T3); SOCIAL Phase 1 (2026-11-13): 162 -> 163 — social_send is confirm-gated; GAPS-8 scheduled-agents pack (2026-11-13): 163 -> 164 — scheduled_agents is confirm-gated; round-3 fix #4 (2026-11-19): 164 -> 165 — one new tool run_plan; fix #32 follow-up (2026-11-19): 165 -> 166 — run_anticipation_routine classified confirm-gated per parent ruling; round-3 section F fix F-F303 (2026-11-21): 166 -> 167 — notify_user classified confirm-gated; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7 (2026-12-04): confirm_gated 171 -> 172 — mic_control joins the confirm gate (free -> confirm).; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 230 -> 261

    def test_translations_not_in_free_set(self):
        from core.funnel.tools_gate_free import _FREE_BY_DESIGN
        self.assertNotIn("translations", _FREE_BY_DESIGN)

    def test_readclass(self):
        from core.funnel.tools_gate_readclass import _is_read_class
        self.assertTrue(_is_read_class(
            "translations", {"action": "status"}))
        self.assertTrue(_is_read_class(
            "translations", {"action": "events"}))
        for action, kind in (("project", "list"), ("project", "get"),
                             ("key", "list"), ("key", "get"),
                             ("translation", "get"),
                             ("translation", "list"),
                             ("translation", "missing")):
            self.assertTrue(_is_read_class(
                "translations", {"action": action, "kind": kind}),
                (action, kind))
        for action, kind in (("project", "add"),
                             ("project", "remove"), ("key", "add"),
                             ("key", "remove"), ("translation", "set"),
                             ("translate", None), ("import", None),
                             ("export", None)):
            self.assertFalse(_is_read_class(
                "translations", {"action": action, "kind": kind}),
                (action, kind))


class TestProjectKey(_TolgeeBase):
    def test_project_add_list_get_remove(self):
        pid = self._project()
        self.assertEqual(pid, "PRJ-0001")
        out = self._t(action="project", kind="list")
        self.assertEqual(len(out["projects"]), 1)
        out = self._t(action="project", kind="get", project="Demo")
        self.assertEqual(out["project"]["name"], "Demo")
        self.assertEqual(out["project"]["base_language"], "en")
        out = self._t(action="project", kind="remove", project=pid)
        self.assertEqual(out["status"], "ok")
        self.assertIn("0 key(s)", out["message"])
        out = self._t(action="project", kind="list")
        self.assertEqual(out["projects"], [])

    def test_project_duplicate_and_unknown_refused(self):
        self._project()
        out = self._t(action="project", kind="add", name="Demo",
                      base_language="en")
        self.assertEqual(out["status"], "error")
        self.assertIn("already exists", out["message"])
        out = self._t(action="project", kind="get", project="Nope")
        self.assertEqual(out["status"], "error")
        self.assertIn("no project", out["message"])

    def test_project_bad_base_language_refused(self):
        out = self._t(action="project", kind="add", name="Bad",
                      base_language="english")
        self.assertEqual(out["status"], "error")
        self.assertIn("language code", out["message"])

    def test_key_add_list_get_remove(self):
        pid = self._project()
        kid = self._key(pid, "home.title", description="Home title",
                        tags="home,nav")
        self.assertEqual(kid, "KEY-0001")
        out = self._t(action="key", kind="list", project=pid)
        self.assertEqual(len(out["keys"]), 1)
        self.assertEqual(out["keys"][0]["name"], "home.title")
        out = self._t(action="key", kind="get", project=pid,
                      key="home.title")
        self.assertEqual(out["key"]["description"], "Home title")
        self.assertEqual(out["key"]["tags"], "home,nav")
        self.assertEqual(out["key"]["translations"], {})
        out = self._t(action="key", kind="remove", project=pid,
                      key="home.title")
        self.assertEqual(out["status"], "ok")
        self.assertIn("0 translation(s)", out["message"])

    def test_key_duplicate_bad_name_and_unknown_refused(self):
        pid = self._project()
        self._key(pid, "home.title")
        out = self._t(action="key", kind="add", project=pid,
                      name="home.title")
        self.assertEqual(out["status"], "error")
        self.assertIn("already exists", out["message"])
        out = self._t(action="key", kind="add", project=pid,
                      name="bad key")
        self.assertEqual(out["status"], "error")
        self.assertIn("spaces", out["message"])
        out = self._t(action="key", kind="get", project=pid,
                      key="nope")
        self.assertEqual(out["status"], "error")
        self.assertIn("no key", out["message"])

    def test_project_remove_names_counts(self):
        pid = self._project()
        self._key(pid, "a")
        self._key(pid, "b")
        self._set(pid, "a", "en", "A")
        self._set(pid, "b", "en", "B")
        out = self._t(action="project", kind="remove", project=pid)
        self.assertIn("2 key(s)", out["message"])
        self.assertIn("2 translation(s)", out["message"])


class TestTranslation(_TolgeeBase):
    def test_set_get_list_missing(self):
        pid = self._project()
        self._key(pid, "home.title")
        self._key(pid, "home.sub")
        self._set(pid, "home.title", "en", "Welcome")
        out = self._t(action="translation", kind="get", project=pid,
                      key="home.title", language="en")
        self.assertEqual(out["translation"]["text"], "Welcome")
        self.assertEqual(out["translation"]["source"], "human")
        out = self._t(action="translation", kind="missing",
                      project=pid, language="hi")
        self.assertEqual(out["missing"], ["home.sub", "home.title"])
        out = self._t(action="translation", kind="list", project=pid,
                      language="en")
        self.assertEqual(len(out["translations"]), 1)

    def test_set_overwrites(self):
        pid = self._project()
        self._key(pid, "a")
        self._set(pid, "a", "en", "One")
        self._set(pid, "a", "en", "Two")
        out = self._t(action="translation", kind="get", project=pid,
                      key="a", language="en")
        self.assertEqual(out["translation"]["text"], "Two")

    def test_get_missing_translation_refused_with_names(self):
        pid = self._project()
        self._key(pid, "a")
        out = self._t(action="translation", kind="get", project=pid,
                      key="a", language="hi")
        self.assertEqual(out["status"], "error")
        self.assertIn("no hi translation", out["message"])

    def test_bad_language_and_long_text_refused(self):
        pid = self._project()
        self._key(pid, "a")
        out = self._t(action="translation", kind="set", project=pid,
                      key="a", language="english", text="x")
        self.assertEqual(out["status"], "error")
        out = self._t(action="translation", kind="set", project=pid,
                      key="a", language="en", text="x" * 5001)
        self.assertEqual(out["status"], "error")
        self.assertIn("5000", out["message"])

    def test_unknown_action_and_kind_refused(self):
        out = self._t(action="explode")
        self.assertEqual(out["status"], "error")
        pid = self._project()
        out = self._t(action="project", kind="explode", project=pid)
        self.assertEqual(out["status"], "error")


class TestParsers(_TolgeeBase):
    def test_json_flat_and_nested(self):
        pairs = tr._parse_json_bytes(
            b'{"a": "A", "home": {"title": "T", "sub": {"x": "X"}}}')
        self.assertEqual(pairs, {"a": "A", "home.title": "T",
                                 "home.sub.x": "X"})

    def test_json_bad_and_empty_refused(self):
        for raw in (b"{not json", b"[]", b"{}", b'{"a": 1}'):
            with self.assertRaises(tr._Refusal):
                tr._parse_json_bytes(raw)

    def test_po_basic_multiline_and_ctxt(self):
        po = (b'msgid ""\nmsgstr ""\n"Project-Id-Version: x\\n"\n\n'
              b'msgid "hello"\nmsgstr "bonjour"\n\n'
              b'msgid "long"\nmsgstr "first "\n"second"\n\n'
              b'msgctxt "menu"\nmsgid "file"\nmsgstr "fichier"\n')
        pairs = tr._parse_po_bytes(po)
        self.assertEqual(pairs["hello"], "bonjour")
        self.assertEqual(pairs["long"], "first second")
        self.assertEqual(pairs["menu|file"], "fichier")
        self.assertNotIn("", pairs)

    def test_po_plural_refused(self):
        with self.assertRaises(tr._Refusal):
            tr._parse_po_bytes(b'msgid "one"\nmsgid_plural "many"\n'
                               b'msgstr[0] "un"\n')

    def test_xliff_namespaced_with_target_language(self):
        xlf = (b'<?xml version="1.0" encoding="UTF-8"?>\n'
               b'<xliff version="1.2" '
               b'xmlns="urn:oasis:names:tc:xliff:document:1.2">\n'
               b'  <file source-language="en" target-language="fr"'
               b' datatype="plaintext">\n    <body>\n'
               b'      <trans-unit id="hello">\n'
               b'        <source>Hello</source>\n'
               b'        <target>Bonjour</target>\n'
               b'      </trans-unit>\n'
               b'      <trans-unit id="untranslated">\n'
               b'        <source>Only source</source>\n'
               b'      </trans-unit>\n'
               b'    </body>\n  </file>\n</xliff>\n')
        pairs, lang = tr._parse_xliff_bytes(xlf)
        self.assertEqual(pairs, {"hello": "Bonjour"})
        self.assertEqual(lang, "fr")

    def test_xliff_bad_root_and_no_units_refused(self):
        with self.assertRaises(tr._Refusal):
            tr._parse_xliff_bytes(b"<html></html>")
        with self.assertRaises(tr._Refusal):
            tr._parse_xliff_bytes(
                b'<xliff version="1.2"><file></file></xliff>')

    def test_export_writers(self):
        pairs = {"b": "Bee", "a": "Ay"}
        data = tr._export_json(pairs)
        self.assertEqual(json.loads(data), pairs)
        po = tr._export_po(pairs, "Demo").decode("utf-8")
        self.assertIn('msgid "a"\nmsgstr "Ay"', po)
        self.assertIn('msgid "b"\nmsgstr "Bee"', po)
        xlf = tr._export_xliff(pairs, {"a": "A", "b": "B"}, "en",
                               "fr").decode("utf-8")
        self.assertIn('<trans-unit id="a">', xlf)
        self.assertIn("<source>A</source>", xlf)
        self.assertIn("<target>Ay</target>", xlf)
        self.assertIn('target-language="fr"', xlf)


class TestImportExport(_TolgeeBase):
    def _write(self, name, data):
        path = os.path.join(self.tmp, name)
        with open(path, "wb") as fh:
            fh.write(data if isinstance(data, bytes)
                     else data.encode("utf-8"))
        return path

    def test_json_import_and_counts(self):
        pid = self._project()
        path = self._write("hi.json", json.dumps(
            {"home": {"title": "स्वागत"}, "bye": "अलविदा"}))
        out = self._t(action="import", project=pid, language="hi",
                      file=path)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["created"], 2)
        self.assertEqual(out["updated"], 2)
        self.assertEqual(out["skipped"], 0)
        out = self._t(action="import", project=pid, language="hi",
                      file=path)
        self.assertEqual(out["created"], 0)
        self.assertEqual(out["skipped"], 2)
        out = self._t(action="translation", kind="list", project=pid,
                      language="hi")
        self.assertEqual(len(out["translations"]), 2)
        self.assertEqual(out["translations"][0]["source"], "import")

    def test_po_round_trip(self):
        pid = self._project()
        self._key(pid, "hello")
        self._set(pid, "hello", "en", "Hello")
        self._set(pid, "hello", "fr", "Bonjour")
        path = os.path.join(self.tmp, "fr.po")
        out = self._t(action="export", project=pid, language="fr",
                      format="po", file=path)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["keys"], 1)
        pid2 = self._project(name="Second")
        out = self._t(action="import", project=pid2, language="fr",
                      file=path)
        self.assertEqual(out["created"], 1)
        out = self._t(action="translation", kind="get", project=pid2,
                      key="hello", language="fr")
        self.assertEqual(out["translation"]["text"], "Bonjour")

    def test_xliff_round_trip_without_language_arg(self):
        pid = self._project()
        self._key(pid, "hello")
        self._set(pid, "hello", "en", "Hello")
        self._set(pid, "hello", "de", "Hallo")
        path = os.path.join(self.tmp, "de.xlf")
        out = self._t(action="export", project=pid, language="de",
                      format="xliff", file=path)
        self.assertEqual(out["status"], "ok", out)
        pid2 = self._project(name="Second")
        out = self._t(action="import", project=pid2, file=path)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["language"], "de")
        out = self._t(action="translation", kind="get", project=pid2,
                      key="hello", language="de")
        self.assertEqual(out["translation"]["text"], "Hallo")

    def test_json_export_default_path(self):
        pid = self._project()
        self._key(pid, "hello")
        self._set(pid, "hello", "en", "Hello")
        out = self._t(action="export", project=pid, language="en",
                      format="json")
        self.assertEqual(out["status"], "ok", out)
        self.assertTrue(os.path.exists(out["file"]))
        self.assertEqual(json.loads(open(out["file"],
                                        encoding="utf-8").read()),
                         {"hello": "Hello"})

    def test_import_bad_extension_too_big_and_unknown_refused(self):
        pid = self._project()
        bad = self._write("notes.txt", "hello")
        out = self._t(action="import", project=pid, language="hi",
                      file=bad)
        self.assertEqual(out["status"], "error")
        self.assertIn(".json", out["message"])
        big = self._write("big.json", b"x" * (2 * 1024 * 1024 + 1))
        out = self._t(action="import", project=pid, language="hi",
                      file=big)
        self.assertEqual(out["status"], "error")
        self.assertIn("2 MB", out["message"])
        out = self._t(action="import", project=pid, language="hi",
                      file=os.path.join(self.tmp, "missing.json"))
        self.assertEqual(out["status"], "error")

    def test_export_bad_format_refused(self):
        pid = self._project()
        out = self._t(action="export", project=pid, language="en",
                      format="yaml")
        self.assertEqual(out["status"], "error")
        self.assertIn("json, po, xliff", out["message"])


class TestTranslate(_TolgeeBase):
    def test_translate_one_key_with_source_hash(self):
        pid = self._project()
        self._key(pid, "home.title")
        self._set(pid, "home.title", "en", "Welcome home")
        out = self._t(action="translate", project=pid,
                      key="home.title", target_languages=["de"],
                      _client_factory=lambda kind, value: self.client)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["translated"], {"de": ["home.title"]})
        self.assertEqual(out["failed"], [])
        out = self._t(action="translation", kind="get", project=pid,
                      key="home.title", language="de")
        self.assertEqual(out["translation"]["text"],
                         "Willkommen daheim")
        self.assertEqual(out["translation"]["source"], "machine")
        import hashlib
        self.assertEqual(
            out["translation"]["source_hash"],
            hashlib.sha256(b"Welcome home").hexdigest())

    def test_retranslate_skips_already_translated(self):
        pid = self._project()
        self._key(pid, "home.title")
        self._set(pid, "home.title", "en", "Welcome home")
        self._t(action="translate", project=pid, key="home.title",
                target_languages=["de"], _client_factory=lambda kind, value: self.client)
        out = self._t(action="translate", project=pid,
                      key="home.title", target_languages=["de"],
                      _client_factory=lambda kind, value: self.client)
        self.assertEqual(out["translated"], {"de": []})
        self.assertEqual(out["skipped"], ["home.title:de"])

    def test_translate_all_missing_keys(self):
        pid = self._project()
        self._key(pid, "a")
        self._key(pid, "b")
        self._set(pid, "a", "en", "A")
        self._set(pid, "b", "en", "B")
        self._set(pid, "b", "de", "B-de")
        out = self._t(action="translate", project=pid,
                      target_languages=["de"], _client_factory=lambda kind, value: self.client)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["translated"], {"de": ["a"]})
        self.assertEqual(out["skipped"], [])

    def test_translate_without_source_text_fails_honestly(self):
        pid = self._project()
        self._key(pid, "a")
        out = self._t(action="translate", project=pid, key="a",
                      target_languages=["de"], _client_factory=lambda kind, value: self.client)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["translated"], {"de": []})
        self.assertEqual(len(out["failed"]), 1)
        self.assertIn("no en text", out["failed"][0])

    def test_translate_without_signin_refuses(self):
        # Brain track Phase 1: the refusal is the sign-in wording
        # (was "no Gemini key").
        pid = self._project()
        self._key(pid, "a")
        self._set(pid, "a", "en", "A")
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=(None, None)):
            out = self._t(action="translate", project=pid, key="a",
                          target_languages=["de"])
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(len(out["failed"]), 1)
        self.assertIn("not signed in with Google", out["failed"][0])

    def test_translate_source_language_as_target_refused(self):
        pid = self._project()
        out = self._t(action="translate", project=pid,
                      target_languages=["en"], _client_factory=lambda kind, value: self.client)
        self.assertEqual(out["status"], "error")
        self.assertIn("already translated", out["message"])


class TestStore(_TolgeeBase):
    def test_reads_never_create_the_store(self):
        out = self._t(action="status")
        self.assertEqual(out["status"], "ok")
        self.assertFalse(os.path.exists(
            os.path.join(self.tmp, "translations.sqlite3")))
        out = self._t(action="events", kind="verify")
        self.assertTrue(out["chain_ok"])

    def test_status_counts_and_events_verify(self):
        pid = self._project()
        self._key(pid, "a")
        self._set(pid, "a", "en", "A")
        out = self._t(action="status")
        self.assertEqual(out["projects"], 1)
        self.assertEqual(out["keys"], 1)
        self.assertEqual(out["translations"], 1)
        self.assertEqual(out["languages"], 1)
        self.assertTrue(out["chain_ok"])
        out = self._t(action="events", kind="list")
        self.assertGreaterEqual(len(out["events"]), 3)
        out = self._t(action="events", kind="verify")
        self.assertTrue(out["chain_ok"])

    def test_tampered_ledger_fails_verification(self):
        pid = self._project()
        self._key(pid, "a")
        conn = sqlite3.connect(
            os.path.join(self.tmp, "translations.sqlite3"))
        conn.execute("UPDATE events SET hash = ? WHERE id = 1",
                     ("0" * 64,))
        conn.commit()
        conn.close()
        out = self._t(action="events", kind="verify")
        self.assertEqual(out["status"], "error")
        self.assertIn("BROKEN", out["message"])

    def test_limit_bounds(self):
        pid = self._project()
        out = self._t(action="key", kind="list", project=pid, limit=0)
        self.assertEqual(out["status"], "error")
        out = self._t(action="key", kind="list", project=pid,
                      limit=101)
        self.assertEqual(out["status"], "error")

    def test_no_foreign_imports(self):
        """The module imports only stdlib + the tree's config."""
        import ast
        path = os.path.join(_TREE, "core", "translations.py")
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(
                        alias.name.split(".")[0],
                        ("tolgee", "requests", "polib", "lxml"),
                        alias.name)
            if isinstance(node, ast.ImportFrom):
                self.assertNotIn(
                    (node.module or "").split(".")[0],
                    ("tolgee", "requests", "polib", "lxml"),
                    node.module)


if __name__ == "__main__":
    unittest.main()
