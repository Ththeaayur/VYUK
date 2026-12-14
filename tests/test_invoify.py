"""Suite for the invoice pack (R19-5, al1abb/invoify inspiration).

Covers: the tool is registered (747 total, 15 properties, required
action, additionalProperties False); the licence marker accepts
EITHER state (PROPOSED or Parent-ruled — the parent flips it after
the worker's run); the census pins (747/382/365/161, params 1987,
grouped 745, closed 746, verified 299); the gate (send is
confirm-gated, the rest free, unknown fails closed); the PDF writer
(all three templates verify structurally, pagination, summary-only,
structural tampering fails); the render flow (order-based and
standalone invoices, supplied-lines total must match, the seller
record, the ledger); the send_email attachments extension (a missing
file refuses before anything is mailed); the store (reads never
create the file); no foreign imports (stdlib + tree config only).
"""
try:
    from _census import CLOSED_SCHEMA_COUNT, CONFIRM_COUNT, GROUPED_COUNT, PARAM_COUNT, TOOL_COUNT
except ImportError:
    from tests._census import CLOSED_SCHEMA_COUNT, CONFIRM_COUNT, GROUPED_COUNT, PARAM_COUNT, TOOL_COUNT

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import unittest

import core.invoice as invoice_mod
from core.funnel.tools_registry import tools as _tools

_HERE = os.path.dirname(os.path.abspath(__file__))
_TREE = os.path.dirname(_HERE)


class _InvoiceBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="invoify_test_")
        self._old_data_dir = invoice_mod.DATA_DIR
        invoice_mod.DATA_DIR = self.tmp
        # An erp store in the same temp DATA_DIR, with a customer, a
        # product, a sales order and an invoice (order-based).
        import core.erp as erp_mod
        self._old_erp_data_dir = erp_mod.DATA_DIR
        erp_mod.DATA_DIR = self.tmp
        self.erp_mod = erp_mod
        self.store = invoice_mod._InvoiceStore(
            path=os.path.join(self.tmp, "invoice.sqlite3"))

    def tearDown(self):
        invoice_mod.DATA_DIR = self._old_data_dir
        self.erp_mod.DATA_DIR = self._old_erp_data_dir
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make_erp_invoice(self):
        """Create a customer + product + sales order + invoice in the
        temp erp store. Returns the invoice id."""
        erp = self.erp_mod.erp
        out = erp(action="customer", kind="add", name="Priya Sharma",
                  email="priya@example.com", company="Sharma Traders")
        self.assertIn("CUS-0001", out, out)
        out = erp(action="product", kind="add", name="Widget A",
                  price_cents=50000, quantity=10)
        self.assertIn("PRD-0001", out, out)
        out = erp(action="sales_order", kind="create",
                  customer_id="CUS-0001",
                  lines=[{"product_id": "PRD-0001", "quantity": 2}])
        self.assertIn("SO-0001", out, out)
        out = erp(action="invoice", kind="create", order_id="SO-0001",
                  due_date="2026-12-01", note="Thank you.")
        self.assertIn("INV-0001", out, out)
        return "INV-0001"

    def _render(self, **kw):
        kw.setdefault("invoice_id", "INV-0001")
        return invoice_mod.invoice(action="render", _store=self.store,
                                   **kw)


class TestRegistry(_InvoiceBase):
    def test_invoice_registered(self):
        decls = _tools.get_declarations()
        names = [d["name"] for d in decls]
        self.assertEqual(len(decls), TOOL_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; R19-6 tolgee pack (2026-11-12): 747 -> 748; R19-7 spoolman pack (2026-11-12): 748 -> 749; R19-8 djangocrm pack (2026-11-12): 749 -> 750; R19-10 vroom pack (2026-11-12): 750 -> 751; GAPS-7 connectors pack (2026-11-13): 751 -> 752; SOCIAL Phase 1 (2026-11-13): 752 -> 753; GAPS-8 scheduled-agents pack (2026-11-13): 753 -> 754; Click-anywhere (2026-11-14): 754 -> 755 — one new tool click_anywhere; field-check fix #32 (2026-11-18): 755 -> 756 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 756 -> 757 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 757 -> 758 — one new tool get_morning_briefing; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930
        self.assertEqual(len(set(names)), TOOL_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; R19-6 tolgee pack (2026-11-12): 747 -> 748; R19-7 spoolman pack (2026-11-12): 748 -> 749; R19-8 djangocrm pack (2026-11-12): 749 -> 750; R19-10 vroom pack (2026-11-12): 750 -> 751; GAPS-7 connectors pack (2026-11-13): 751 -> 752; SOCIAL Phase 1 (2026-11-13): 752 -> 753; GAPS-8 scheduled-agents pack (2026-11-13): 753 -> 754; Click-anywhere (2026-11-14): 754 -> 755 — one new tool click_anywhere; field-check fix #32 (2026-11-18): 755 -> 756 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 756 -> 757 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 757 -> 758 — one new tool get_morning_briefing; Stage 0 features batch 2 (Group E, 2026-11-22): 758 -> 762 — find_free_slots, snooze_email, cancel_calendar_event, reschedule_calendar_event added; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        self.assertIn("invoice", names)
        self.assertEqual(names.count("invoice"), 1)

    def test_invoice_declaration(self):
        decls = _tools.get_declarations()
        inv = [d for d in decls if d["name"] == "invoice"][0]
        self.assertEqual(len(inv["parameters"]["properties"]), 15)
        self.assertEqual(inv["parameters"]["required"], ["action"])
        self.assertIs(inv["parameters"]["additionalProperties"], False)

    def test_send_email_gains_attachments(self):
        decls = _tools.get_declarations()
        se = [d for d in decls if d["name"] == "send_email"][0]
        self.assertIn("attachments", se["parameters"]["properties"])
        self.assertEqual(len(se["parameters"]["properties"]), 6)
        self.assertEqual(se["parameters"]["required"],
                         ["to", "subject", "body"])

    def test_params_total(self):
        decls = _tools.get_declarations()
        total = sum(len(d["parameters"]["properties"]) for d in decls)
        self.assertEqual(total, PARAM_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 2348 -> 2351 — 3 new props (provider on get_spend_meter, test_provider_key, delete_api_key); Wave 2 wiring fix (2026-12-06): 2337 -> 2348 — stop_goal (1 prop; re-bases the stale 2337 pin, live was 2347 at the 421f0a9 merge); R19-6 tolgee pack (2026-11-12): 1987 -> 2002 — translations adds 15 properties; R19-7 spoolman pack (2026-11-12): 2002 -> 2024 — filament adds 22 properties; R19-8 djangocrm pack (2026-11-12): 2024 -> 2045 — deals adds 21 properties; R19-10 vroom pack (2026-11-12): 2045 -> 2053 — vehicle_routes adds 8 properties; GAPS-7 connectors pack (2026-11-13): 2053 -> 2055 — sync_updates adds 2 properties; SOCIAL Phase 1 (2026-11-13): 2055 -> 2060 — social_send adds 5 properties; GAPS-8 scheduled-agents pack (2026-11-13): 2060 -> 2063 — scheduled_agents adds 3 properties; GAPS-20 loopback-meeting pack (2026-11-13): 2063 -> 2064 — start_meeting gains system_audio; Click-anywhere (2026-11-14): 2064 -> 2073 — click_anywhere's 9 properties; RET-2 (2026-11-15): 2073 -> 2076 — scheduled_agents gains 3 properties (name, steps, schedule); Voice-control batch (2026-11-16): 2076 -> 2077 — click_anywhere gains confirm (C4 ask resolver); field-check fix #32 (2026-11-18): 2077 -> 2078 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 2078 -> 2079 — one new tool run_plan; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 2351 -> 2461; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3

    def test_closed_total(self):
        decls = _tools.get_declarations()
        closed = sum(1 for d in decls
                     if d["parameters"].get("additionalProperties")
                     is False)
        self.assertEqual(closed, CLOSED_SCHEMA_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 862 -> 867 — 5 new tools, all closed schemas; Wave 2 wiring fix (2026-12-06): 861 -> 862 — stop_goal; R19-6 tolgee pack (2026-11-12): 746 -> 747 — translations added (additionalProperties False by the registry default, so the new tool is closed); R19-7 spoolman pack (2026-11-12): 747 -> 748 — filament added (additionalProperties False by the registry default, so the new tool is closed); R19-8 djangocrm pack (2026-11-12): 748 -> 749 — deals added (additionalProperties False by the registry default, so the new tool is closed); R19-10 vroom pack (2026-11-12): 749 -> 750 — vehicle_routes added (additionalProperties False by the registry default, so the new tool is closed); GAPS-7 connectors pack (2026-11-13): 750 -> 751 — sync_updates added (additionalProperties False by the registry default, so the new tool is closed); SOCIAL Phase 1 (2026-11-13): 751 -> 752 — social_send added (additionalProperties False by the registry default, so the new tool is closed); GAPS-8 scheduled-agents pack (2026-11-13): 752 -> 753 — scheduled_agents added (additionalProperties False by the registry default, so the new tool is closed); Click-anywhere (2026-11-14): 753 -> 754 — click_anywhere's schema is closed; field-check fix #32 (2026-11-18): 754 -> 755 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 755 -> 756 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 756 -> 757 — one new tool get_morning_briefing; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 867 -> 929

    def test_grouped_total(self):
        from core.catalogue_snapshot import GROUP_MEMBERS
        grouped = sum(len(m) for m in GROUP_MEMBERS.values())
        self.assertEqual(grouped, GROUPED_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; R19-6 tolgee pack (2026-11-12): 745 -> 746 — translations grouped in Everyday skills; R19-7 spoolman pack (2026-11-12): 746 -> 747 — filament grouped in Everyday skills; R19-8 djangocrm pack (2026-11-12): 747 -> 748 — deals grouped in Everyday skills; R19-10 vroom pack (2026-11-12): 748 -> 749 — vehicle_routes grouped in Everyday skills; GAPS-7 connectors pack (2026-11-13): 749 -> 750 — sync_updates grouped in Your world; SOCIAL Phase 1 (2026-11-13): 750 -> 751 — social_send grouped in Your world; GAPS-8 scheduled-agents pack (2026-11-13): 751 -> 752 — scheduled_agents grouped in Your world; field-check fix #32 (2026-11-18): 752 -> 753 — one new tool run_anticipation_routine; round-3 fix #4 (2026-11-19): 753 -> 754 — one new tool run_plan; round-3 fix Q6 (2026-11-19): 754 -> 755 — one new tool get_morning_briefing; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; UI Phase 2 (2026-11-25): grouped 769 -> 772 — click_anywhere + 2 plugin tools join the catalogue; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930

    def test_licence_marker_either_state(self):
        """The licence test accepts EITHER marker state (the parent
        flips it after the worker's run)."""
        path = os.path.join(_TREE, "core", "invoice.py")
        text = open(path, encoding="utf-8").read()
        self.assertTrue(
            "PROPOSED — parent rules" in text
            or "Parent-ruled (licence, 2026-11-12)" in text,
            "the licence marker must be PROPOSED or Parent-ruled")
        self.assertIn("MIT", text)
        # The copyright line wraps across two lines in the
        # docstring, so collapse whitespace before checking it.
        flat = " ".join(text.split())
        self.assertIn("Copyright (c) 2023 Ali Abbasov", flat)
        self.assertIn("no code adopted", text)


class TestGate(_InvoiceBase):
    def test_send_is_confirm_gated(self):
        from core.funnel.tools_gate import _needs_confirmation
        self.assertTrue(_needs_confirmation(
            "invoice", {"action": "send"}))

    def test_render_template_seller_and_reads_are_free(self):
        from core.funnel.tools_gate import _needs_confirmation as _gate_nc
        from tests._gate_state import unproven_session, user_started_session
        with unproven_session():
            self.assertTrue(_gate_nc('invoice', {'action': 'render'}))
        with user_started_session():
            from core.funnel.tools_gate import _needs_confirmation
            for action in ("render", "template", "seller", "list", "get",
                           "status", "events"):
                self.assertFalse(_needs_confirmation(
                    "invoice", {"action": action}), action)

    def test_unknown_action_gates_fail_closed(self):
        from core.funnel.tools_gate import _needs_confirmation
        self.assertTrue(_needs_confirmation(
            "invoice", {"action": "explode"}))
        self.assertTrue(_needs_confirmation("invoice", {}))

    def test_invoice_in_confirm_set(self):
        from core.funnel.tools_gate_confirm import _CONFIRM_GATE_TOOLS
        self.assertIn("invoice", _CONFIRM_GATE_TOOLS)
        self.assertEqual(len(_CONFIRM_GATE_TOOLS), CONFIRM_COUNT)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 228 -> 230 — delete_api_key (T3) + disconnect_google (T3); R19-6 tolgee pack (2026-11-12): 161 -> 162 — translations is confirm-gated for translate; SOCIAL Phase 1 (2026-11-13): 162 -> 163 — social_send is confirm-gated; GAPS-8 scheduled-agents pack (2026-11-13): 163 -> 164 — scheduled_agents is confirm-gated; round-3 fix #4 (2026-11-19): 164 -> 165 — one new tool run_plan; fix #32 follow-up (2026-11-19): 165 -> 166 — run_anticipation_routine classified confirm-gated per parent ruling; round-3 section F fix F-F303 (2026-11-21): 166 -> 167 — notify_user classified confirm-gated; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7 (2026-12-04): confirm_gated 171 -> 172 — mic_control joins the confirm gate (free -> confirm).; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 230 -> 261

    def test_invoice_not_in_free_set(self):
        from core.funnel.tools_gate_free import _FREE_BY_DESIGN
        self.assertNotIn("invoice", _FREE_BY_DESIGN)

    def test_readclass(self):
        from core.funnel.tools_gate_readclass import _is_read_class
        for action in ("list", "get", "status", "events", "template"):
            self.assertTrue(_is_read_class(
                "invoice", {"action": action}), action)
        for action in ("render", "send", "seller"):
            self.assertFalse(_is_read_class(
                "invoice", {"action": action}), action)


class TestPdfWriter(_InvoiceBase):
    def _data(self, lines=None):
        return {"id": "INV-0001",
                "customer": {"id": "CUS-0001", "name": "Priya Sharma",
                             "email": "priya@example.com",
                             "phone": "98765 43210",
                             "company": "Sharma Traders"},
                "order_id": "SO-0001", "total_cents": 123456,
                "paid_cents": 23456, "status": "open",
                "due_date": "2026-12-01", "note": "Thank you.",
                "created": 0.0,
                "lines": lines if lines is not None else [
                    {"description": "Widget A", "quantity": 2,
                     "unit_cents": 50000, "line_total": 100000}],
                "lines_from": "order"}

    def test_all_templates_verify(self):
        seller = {"name": "Aayur Supplies",
                  "address": "IIT Bombay, Powai, Mumbai",
                  "email": "sales@aayur.example",
                  "phone": "022 1234 5678"}
        for template in ("classic", "modern", "minimal"):
            pages = invoice_mod._layout_invoice(
                self._data(), template, seller)
            path = os.path.join(self.tmp, "t_%s.pdf" % template)
            sha, count = invoice_mod._write_pdf(path, pages)
            raw = open(path, "rb").read()
            ok, verified, err = invoice_mod._verify_pdf_bytes(raw)
            self.assertTrue(ok, "%s: %s" % (template, err))
            self.assertEqual(verified, count)
            self.assertEqual(sha, hashlib.sha256(raw).hexdigest())
            self.assertTrue(raw.startswith(b"%PDF-"))

    def test_pagination(self):
        lines = [{"description": "Item %03d" % i, "quantity": 1,
                  "unit_cents": 100, "line_total": 100}
                 for i in range(120)]
        data = self._data(lines)
        data["total_cents"] = 12000
        pages = invoice_mod._layout_invoice(data, "classic", None)
        path = os.path.join(self.tmp, "long.pdf")
        sha, count = invoice_mod._write_pdf(path, pages)
        raw = open(path, "rb").read()
        ok, verified, err = invoice_mod._verify_pdf_bytes(raw)
        self.assertTrue(ok, err)
        self.assertGreater(count, 1)
        self.assertEqual(verified, count)

    def test_summary_only_invoice(self):
        data = self._data([])
        data["order_id"] = None
        pages = invoice_mod._layout_invoice(data, "classic", None)
        path = os.path.join(self.tmp, "summary.pdf")
        sha, count = invoice_mod._write_pdf(path, pages)
        raw = open(path, "rb").read()
        ok, verified, err = invoice_mod._verify_pdf_bytes(raw)
        self.assertTrue(ok, err)
        self.assertEqual(verified, 1)

    def test_structural_tampering_fails(self):
        pages = invoice_mod._layout_invoice(self._data(), "classic",
                                            None)
        path = os.path.join(self.tmp, "good.pdf")
        invoice_mod._write_pdf(path, pages)
        raw = open(path, "rb").read()
        # Truncated.
        ok, _pages, _err = invoice_mod._verify_pdf_bytes(raw[:-100])
        self.assertFalse(ok)
        # Corrupt an xref offset.
        import re as _re
        data = bytearray(raw)
        m = _re.search(rb"\n(\d{10}) 00000 n \n", bytes(data))
        self.assertIsNotNone(m)
        pos = m.start(1)
        data[pos] = ord("9") if data[pos] != ord("9") else ord("8")
        ok, _pages, _err = invoice_mod._verify_pdf_bytes(bytes(data))
        self.assertFalse(ok)
        # Not a PDF.
        ok, _pages, _err = invoice_mod._verify_pdf_bytes(
            b"hello world, not a pdf")
        self.assertFalse(ok)

    def test_no_foreign_imports(self):
        """The module imports only stdlib + the tree's config."""
        import ast
        path = os.path.join(_TREE, "core", "invoice.py")
        tree = ast.parse(open(path, encoding="utf-8").read())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn(
                        alias.name.split(".")[0],
                        ("fpdf", "reportlab", "pypdf", "weasyprint",
                         "pdfkit", "borb"),
                        alias.name)
            if isinstance(node, ast.ImportFrom):
                self.assertNotIn(
                    (node.module or "").split(".")[0],
                    ("fpdf", "reportlab", "pypdf", "weasyprint",
                     "pdfkit", "borb"),
                    node.module)


class TestRenderFlow(_InvoiceBase):
    def test_render_order_based_invoice(self):
        self._make_erp_invoice()
        out = self._render(template="classic")
        self.assertIn("rendered invoice INV-0001", out, out)
        path = os.path.join(self.tmp, "invoice_renders",
                            "INV-0001.pdf")
        self.assertTrue(os.path.isfile(path), out)
        raw = open(path, "rb").read()
        ok, verified, err = invoice_mod._verify_pdf_bytes(raw)
        self.assertTrue(ok, err)
        self.assertEqual(verified, 1)
        # The render record + the ledger.
        row = self.store.get_row("renders", "RND-0001")
        self.assertIsNotNone(row)
        self.assertEqual(row[1], "INV-0001")
        self.assertEqual(row[4], hashlib.sha256(raw).hexdigest())
        ok, count = self.store.verify_chain()
        self.assertTrue(ok)
        self.assertGreaterEqual(count, 1)

    def test_render_all_templates(self):
        self._make_erp_invoice()
        for template in ("classic", "modern", "minimal"):
            out = invoice_mod.invoice(
                action="render", invoice_id="INV-0001",
                template=template,
                output_path=os.path.join(self.tmp, "%s.pdf" % template),
                _store=self.store)
            self.assertIn("rendered invoice INV-0001", out, out)

    def test_render_unknown_invoice_refused(self):
        out = self._render(invoice_id="INV-9999")
        self.assertTrue(out.startswith("refused:"), out)

    def test_render_bad_template_refused(self):
        self._make_erp_invoice()
        out = self._render(template="fancy")
        self.assertTrue(out.startswith("refused:"), out)

    def test_render_standalone_with_supplied_lines(self):
        erp = self.erp_mod.erp
        out = erp(action="customer", kind="add", name="Ravi Kumar")
        self.assertIn("CUS-0001", out, out)
        out = erp(action="invoice", kind="create",
                  customer_id="CUS-0001",
                  lines=[{"product_id": "PRD-9999", "quantity": 1,
                          "price_cents": 1000}])
        # No such product — the erp create refuses; use a real one.
        self.assertTrue(out.startswith("refused:"), out)
        out = erp(action="product", kind="add", name="Gadget",
                  price_cents=1000, quantity=5)
        self.assertIn("PRD-0001", out, out)
        out = erp(action="invoice", kind="create",
                  customer_id="CUS-0001",
                  lines=[{"product_id": "PRD-0001", "quantity": 3}])
        self.assertIn("INV-0001", out, out)
        # The standalone invoice's lines are not stored — supply
        # them at render time; they must total the invoice total.
        out = self._render(lines=[{"description": "Gadget",
                                   "quantity": 3,
                                   "unit_price_cents": 1000}])
        self.assertIn("rendered invoice INV-0001", out, out)
        out = self._render(lines=[{"description": "Gadget",
                                   "quantity": 1,
                                   "unit_price_cents": 1000}])
        self.assertTrue(out.startswith("refused:"), out)
        self.assertIn("must match the invoice", out)

    def test_render_standalone_without_lines(self):
        erp = self.erp_mod.erp
        erp(action="customer", kind="add", name="Ravi Kumar")
        erp(action="product", kind="add", name="Gadget",
            price_cents=1000, quantity=5)
        erp(action="invoice", kind="create", customer_id="CUS-0001",
            lines=[{"product_id": "PRD-0001", "quantity": 3}])
        out = self._render()
        self.assertIn("rendered invoice INV-0001", out, out)

    def test_template_list_and_get(self):
        out = invoice_mod.invoice(action="template", kind="list",
                                  _store=self.store)
        self.assertIn("classic", out)
        self.assertIn("modern", out)
        self.assertIn("minimal", out)
        out = invoice_mod.invoice(action="template", kind="get",
                                  template="modern", _store=self.store)
        self.assertIn("Modern", out)
        out = invoice_mod.invoice(action="template", kind="get",
                                  template="fancy", _store=self.store)
        self.assertTrue(out.startswith("refused:"), out)

    def test_seller_set_and_get(self):
        out = invoice_mod.invoice(action="seller", kind="get",
                                  _store=self.store)
        self.assertIn("No seller details", out)
        out = invoice_mod.invoice(
            action="seller", kind="set", seller_name="Aayur Supplies",
            seller_address="IIT Bombay", seller_email="a@b.example",
            _store=self.store)
        self.assertIn("seller set: Aayur Supplies", out)
        out = invoice_mod.invoice(action="seller", kind="get",
                                  _store=self.store)
        self.assertIn("Aayur Supplies", out)
        self.assertIn("IIT Bombay", out)

    def test_reads_never_create_the_store(self):
        path = os.path.join(self.tmp, "invoice.sqlite3")
        self.assertFalse(os.path.exists(path))
        out = invoice_mod.invoice(action="status", _store=self.store)
        self.assertIn("no renders yet", out)
        self.assertFalse(os.path.exists(path))
        out = invoice_mod.invoice(action="list", _store=self.store)
        self.assertIn("No invoices rendered yet", out)
        self.assertFalse(os.path.exists(path))

    def test_status_and_events(self):
        self._make_erp_invoice()
        self._render()
        out = invoice_mod.invoice(action="status", _store=self.store)
        self.assertIn("1 render(s)", out)
        self.assertIn("ledger intact", out)
        out = invoice_mod.invoice(action="events", kind="verify",
                                  _store=self.store)
        self.assertIn("ledger intact", out)
        out = invoice_mod.invoice(action="events", kind="list",
                                  _store=self.store)
        self.assertIn("invoice.render", out)

    def test_unknown_action_refused(self):
        out = invoice_mod.invoice(action="explode", _store=self.store)
        self.assertTrue(out.startswith("refused:"), out)


class TestSendEmailAttachments(_InvoiceBase):
    def test_missing_attachment_refuses_before_sending(self):
        from core.google_services_gmail import send_email
        out = send_email(to="a@b.example", subject="x", body="y",
                         attachments=["/tmp/does_not_exist_12345.pdf"])
        self.assertIn("no such file", out)

    def test_too_many_attachments_refused(self):
        from core.google_services_gmail import send_email
        out = send_email(to="a@b.example", subject="x", body="y",
                         attachments=["/tmp/a.pdf"] * 6)
        self.assertIn("at most 5 attachments", out)

    def test_send_invoice_without_gmail_refuses_honestly(self):
        """The send action renders the PDF, then the Gmail send
        fails honestly (no Gmail sign-in in the lab) — the render
        record exists, the send does not, and the answer is a
        refusal, never a false success."""
        self._make_erp_invoice()
        out = invoice_mod.invoice(
            action="send", invoice_id="INV-0001", to="priya@example.com",
            _store=self.store)
        self.assertTrue(out.startswith("refused:"), out)
        # The PDF was rendered (the render record exists) but no
        # send record was written.
        self.assertIsNotNone(self.store.get_row("renders", "RND-0001"))
        self.assertEqual(self.store.count("sends"), 0)


if __name__ == "__main__":
    unittest.main()
