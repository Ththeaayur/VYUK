"""Stage 0 features batch 3 (Group F, 2026-11-22): money — items
24 (budget alerts — budget_envelope exists, the over-budget
warning is missing), 25 (price-watch alerts — price_watch
exists, the proactive alert is missing), 26 (portfolio tracker —
missing entirely), 27 (subscription renewal alerts —
subscription_audit exists, renewal dates + warnings are missing).

This suite pins the batch, so it can never regress silently:

- Both new tools are registered, classified (effectful, FREE by
  design, app-state), labelled, grouped (Everyday skills),
  synonymed, and in the evidence table + snapshot with class
  free. Neither is a read or confirm-gated.
- Both are owner-only by construction (L-24): they join
  _OWNER_ONLY_DISPATCHED, and _is_read_action names the read
  half (check_money_alerts always; portfolio list/total) — so a
  money answer is refused in an unproven live-origin session
  (the funnel leg lives in the repro probe; this suite pins the
  gate sets the funnel reads).
- The alert check fires each kind once and dedupes: a standing
  condition never nags; a moved number re-fires; the ledger is
  written atomically and re-read before the claim (A3-atomic).
  A failed price fetch is named honestly, never hidden and never
  counted as an alert.
- The briefing's money section shows standing alerts from
  last-known prices (no fetch), appears only when there are
  lines, and survives a money-read failure with one honest line.
- The portfolio adds, accumulates, lists and totals from real
  holdings + recorded prices; a holding with no recorded price
  is unvalued with the plain line that live quotes are off —
  never a fabricated price. Every add re-reads before claiming
  (A1-store).
- subscription_audit gains renewal_day (1–31): stored values
  become JSON {"monthly": X, "renewal_day": D}, legacy plain
  numbers still read, 'list' shows the next renewal date, and
  _next_renewal clamps to the month's last day.
- Census pins: 772 tools / 386 read / 386 effectful / 170
  confirm-gated / params 2126 / grouped 769 / closed 771 /
  already-verified 320 / §2c rows 386 / labels 697 /
  productivity 152 / desktop offered 76 / assistant offered 73.

Stdlib unittest only. All money-store writes go through a temp
MemoryStore + temp DATA_DIR (the _store seam); all price fetches
go through a stubbed _fetch. No data/ writes, no network.
"""
try:
    from _census import ASSISTANT_OFFERED_COUNT, CLOSED_SCHEMA_COUNT, CONFIRM_COUNT, DESKTOP_OFFERED_COUNT, DESKTOP_RESIDENT_COUNT, EFFECTFUL_COUNT, GROUPED_COUNT, PARAM_COUNT, READ_COUNT, TOOL_COUNT
except ImportError:
    from tests._census import ASSISTANT_OFFERED_COUNT, CLOSED_SCHEMA_COUNT, CONFIRM_COUNT, DESKTOP_OFFERED_COUNT, DESKTOP_RESIDENT_COUNT, EFFECTFUL_COUNT, GROUPED_COUNT, PARAM_COUNT, READ_COUNT, TOOL_COUNT

import calendar
import datetime
import json
import re
import tempfile
import unittest
from pathlib import Path

from core import money_alerts as _ma  # noqa: E402
import core.morning_briefing as _mb  # noqa: E402
import core.skills_money_budget as _budget  # noqa: E402
import core.skills_web6_watch as _watch  # noqa: E402
from core.funnel import tools_gate as _gate  # noqa: E402
from core.funnel import toolbox_tokens as _tokens  # noqa: E402
from core.funnel.tool_classification import (  # noqa: E402
    _CONFIRM_GATE_TOOLS,
    _FREE_BY_DESIGN,
    _READ_ONLY_TOOLS,
)
from core.funnel.tool_profiles import DESKTOP_TOOL_PRIORITY  # noqa: E402
from core.funnel.tools_registry import tools  # noqa: E402
from core import tool_labels as _labels  # noqa: E402
from core.catalogue_groups_data import GROUP_MEMBERS  # noqa: E402

_TZ = datetime.datetime.now().astimezone().tzinfo
_TREE = Path(__file__).resolve().parent.parent
_PAGE_80 = b"<html><body><p>Headphones $80.00 today</p></body></html>"
_PAGE_120 = b"<html><body><p>Headphones $120.00 today</p></body></html>"
_URL = "https://example.com/headphones"


class _TempMoney:
    """Temp MemoryStore + temp DATA_DIR for the money legs."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        from core.memory.memory import MemoryStore  # noqa: E402
        self.store = MemoryStore(self.dir / "assistant.db")
        import core.skills_money_helpers as helpers  # noqa: E402
        import core.config as config_mod  # noqa: E402
        self._old = (helpers._store, _budget._store,
                     config_mod.DATA_DIR, _watch.DATA_DIR)
        helpers._store = lambda: self.store
        _budget._store = lambda: self.store
        config_mod.DATA_DIR = self.dir
        _watch.DATA_DIR = self.dir
        return self

    def __exit__(self, *exc):
        import core.skills_money_helpers as helpers  # noqa: E402
        import core.config as config_mod  # noqa: E402
        (helpers._store, _budget._store,
         config_mod.DATA_DIR, _watch.DATA_DIR) = self._old
        self.tmp.cleanup()
        return False


def _watch_entry(target):
    return {"target": target, "added_at": "",
            "last_price": None, "last_display": "",
            "last_checked": ""}


def _envelope(name, budget, spent):
    return json.dumps({"budget": float(budget), "spent": float(spent)})


class TestRegistration(unittest.TestCase):
    """Both tools registered, classified, labelled, grouped."""

    @classmethod
    def setUpClass(cls):
        cls.decls = {d["name"]: d for d in tools.get_declarations()}

    def test_both_registered_with_handlers(self):
        self.assertIn("check_money_alerts", self.decls)
        self.assertIn("portfolio_tracker", self.decls)
        self.assertTrue(callable(_ma.check_money_alerts))
        self.assertTrue(callable(_budget.portfolio_tracker))

    def test_both_free_app_state_not_read_not_confirm(self):
        for name in ("check_money_alerts", "portfolio_tracker"):
            with self.subTest(tool=name):
                self.assertEqual(_FREE_BY_DESIGN.get(name), "app-state")
                self.assertNotIn(name, _READ_ONLY_TOOLS)
                self.assertNotIn(name, _CONFIRM_GATE_TOOLS)

    def test_both_owner_only_dispatched(self):
        for name in ("check_money_alerts", "portfolio_tracker"):
            self.assertIn(name, _gate._OWNER_ONLY_DISPATCHED)

    def test_is_read_action_branches(self):
        from core.funnel.tool_classification import _is_read_action
        self.assertTrue(_is_read_action("check_money_alerts", {}))
        self.assertTrue(_is_read_action("portfolio_tracker",
                                        {"action": "list"}))
        self.assertTrue(_is_read_action("portfolio_tracker",
                                        {"action": "total"}))
        self.assertFalse(_is_read_action("portfolio_tracker",
                                         {"action": "add"}))
        self.assertFalse(_is_read_action("portfolio_tracker",
                                         {"action": "remove"}))

    def test_desktop_priority_101_both_resident(self):
        self.assertEqual(len(DESKTOP_TOOL_PRIORITY), DESKTOP_RESIDENT_COUNT)  # Run #35 Bug 2 (2026-12-09): 64 -> 74 -> 98 (full-crack close); Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169
        self.assertIn("check_money_alerts", DESKTOP_TOOL_PRIORITY)
        self.assertIn("portfolio_tracker", DESKTOP_TOOL_PRIORITY)

    def test_synonyms_labels_groups(self):
        for name in ("check_money_alerts", "portfolio_tracker"):
            with self.subTest(tool=name):
                self.assertIn(name, _tokens.TOOL_SYNONYMS)
                self.assertIn(name, _labels.TOOL_FRIENDLY_NAMES)
                self.assertIn(name, GROUP_MEMBERS["Everyday skills"])

    def test_portfolio_six_properties_check_no_params(self):
        props = self.decls["portfolio_tracker"]["parameters"]["properties"]
        self.assertEqual(
            set(props),
            {"action", "symbol", "quantity", "buy_price", "price",
             "currency"})
        self.assertEqual(
            self.decls["check_money_alerts"]["parameters"]["properties"],
            {})

    def test_evidence_free_snapshot_app_state(self):
        ev = json.loads(
            (_TREE / "tests" / "_classification_evidence.json")
            .read_text(encoding="utf-8"))
        snap = json.loads(
            (_TREE / "tests" / "_classification_snapshot.json")
            .read_text(encoding="utf-8"))
        for name in ("check_money_alerts", "portfolio_tracker"):
            with self.subTest(tool=name):
                self.assertEqual(ev[name]["class"], "free")
                self.assertEqual(
                    snap[name],
                    {"read": False, "confirm": False,
                     "free": "app-state"})

    def test_section_2c_rows(self):
        doc = (_TREE / "TOOLS_LOOPHOLES_AUDIT.md").read_text(
            encoding="utf-8")
        section = doc[doc.index("## 2c."):doc.index("## 3.")]
        self.assertIn("| `check_money_alerts` | A3-atomic", section)
        self.assertIn("| `portfolio_tracker` | A1-store", section)


class TestBudgetAlerts(unittest.TestCase):
    """Item 24: the over-budget warning, firing once."""

    def test_over_budget_line_only_when_over(self):
        entries = [{"key": "Groceries", "budget": 100.0, "spent": 150.0},
                   {"key": "Fuel", "budget": 50.0, "spent": 50.0}]
        lines = _ma._over_budget_lines(entries)
        self.assertEqual(len(lines), 1)
        self.assertIn("Groceries", lines[0])
        self.assertIn("50.00 OVER budget", lines[0])

    def test_check_fires_once_then_dedupes_then_refires(self):
        with _TempMoney() as tmp:
            tmp.store.save_fact("envelopes", "Groceries",
                                _envelope("Groceries", 100, 150))
            first = _ma.check_money_alerts()
            second = _ma.check_money_alerts()
            tmp.store.save_fact("envelopes", "Groceries",
                                _envelope("Groceries", 100, 160))
            third = _ma.check_money_alerts()
            self.assertIn("Money alerts (1)", first)
            self.assertIn("OVER budget", first)
            self.assertTrue(second.startswith("No money alerts"))
            self.assertIn("OVER budget", third)

    def test_back_under_budget_clears_the_ledger(self):
        with _TempMoney() as tmp:
            tmp.store.save_fact("envelopes", "Groceries",
                                _envelope("Groceries", 100, 150))
            _ma.check_money_alerts()
            tmp.store.save_fact("envelopes", "Groceries",
                                _envelope("Groceries", 100, 90))
            _ma.check_money_alerts()
            ledger = _ma._load_alerts(path=tmp.dir / "money_alerts.json")
            self.assertNotIn("Groceries", ledger["budget"])

    def test_ledger_round_trip_and_corrupt_reads_empty(self):
        with _TempMoney() as tmp:
            path = tmp.dir / "money_alerts.json"
            self.assertTrue(_ma._save_alerts(
                {"budget": {}, "price": {}, "subscription": {}},
                path=path))
            self.assertEqual(
                _ma._load_alerts(path=path),
                {"budget": {}, "price": {}, "subscription": {}})
            path.write_text("{not json", encoding="utf-8")
            self.assertEqual(
                _ma._load_alerts(path=path),
                {"budget": {}, "price": {}, "subscription": {}})

    def test_quiet_money_reports_no_alerts(self):
        with _TempMoney():
            self.assertTrue(
                _ma.check_money_alerts().startswith("No money alerts"))


class TestPriceAlerts(unittest.TestCase):
    """Item 25: the price-watch alert, through the fetch seam."""

    def test_standing_line_from_last_known_price(self):
        watches = {_URL: {"target": 100.0, "last_price": 80.0,
                          "last_display": "$80.00",
                          "last_checked": "2026-11-22T08:00:00"}}
        lines = _ma._price_lines(watches)
        self.assertEqual(len(lines), 1)
        self.assertIn("$80.00", lines[0])
        self.assertIn("2026-11-22T08:00:00", lines[0])

    def test_standing_line_skips_above_target_and_no_target(self):
        watches = {
            _URL: {"target": 100.0, "last_price": 120.0,
                   "last_display": "$120.00", "last_checked": "x"},
            "https://example.com/other": {"target": None,
                                          "last_price": 5.0,
                                          "last_display": "$5.00",
                                          "last_checked": "x"},
            "https://example.com/third": {"target": 10.0,
                                          "last_price": None,
                                          "last_display": "",
                                          "last_checked": ""},
        }
        self.assertEqual(_ma._price_lines(watches), [])

    def test_check_fires_at_target_once_not_above(self):
        with _TempMoney():
            _watch._save_prices({_URL: _watch_entry(100.0)})
            old = _ma._fetch
            try:
                _ma._fetch = lambda u, cap: (_PAGE_80, None, "")
                first = _ma.check_money_alerts()
                second = _ma.check_money_alerts()
                _ma._fetch = lambda u, cap: (_PAGE_120, None, "")
                third = _ma.check_money_alerts()
            finally:
                _ma._fetch = old
            self.assertIn("Price alert", first)
            self.assertIn("80.00", first)
            self.assertTrue(second.startswith("No money alerts"))
            self.assertNotIn("Price alert", third)
            self.assertEqual(_watch._load_prices()[_URL]["last_price"],
                             120.0)

    def test_fetch_failure_named_honestly_never_an_alert(self):
        with _TempMoney():
            _watch._save_prices({_URL: _watch_entry(100.0)})
            old = _ma._fetch
            try:
                _ma._fetch = lambda u, cap: (None, None, "boom")
                out = _ma.check_money_alerts()
            finally:
                _ma._fetch = old
            self.assertIn("Couldn't fetch", out)
            self.assertNotIn("Price alert", out)

    def test_no_price_on_page_named_honestly(self):
        with _TempMoney():
            _watch._save_prices({_URL: _watch_entry(100.0)})
            old = _ma._fetch
            try:
                _ma._fetch = lambda u, cap: (
                    b"<html><body><p>no prices here</p></body></html>",
                    None, "")
                out = _ma.check_money_alerts()
            finally:
                _ma._fetch = old
            self.assertIn("No price found", out)
            self.assertNotIn("Price alert", out)


class TestPortfolio(unittest.TestCase):
    """Item 26: the portfolio tracker."""

    def test_add_list_total_from_real_holdings(self):
        with _TempMoney():
            add1 = _budget.portfolio_tracker(
                action="add", symbol="aapl", quantity=10,
                buy_price=150, price=200)
            add2 = _budget.portfolio_tracker(
                action="add", symbol="MSFT", quantity=5, buy_price=300)
            listed = _budget.portfolio_tracker(action="list")
            total = _budget.portfolio_tracker(action="total")
            self.assertIn("Added 'AAPL'", add1)
            self.assertIn("2,000.00", add1)
            self.assertIn("Added 'MSFT'", add2)
            self.assertIn("AAPL — 10 held", listed)
            self.assertIn("no recorded price — live quotes are off",
                          listed)
            self.assertIn("Invested: 3,000.00", total)
            self.assertIn("Current value: 2,000.00", total)
            self.assertIn("Unvalued: MSFT", total)

    def test_add_accumulates_and_keeps_old_prices(self):
        with _TempMoney():
            _budget.portfolio_tracker(
                action="add", symbol="AAPL", quantity=10,
                buy_price=150, price=200)
            again = _budget.portfolio_tracker(
                action="add", symbol="aapl", quantity=5)
            listed = _budget.portfolio_tracker(action="list")
            self.assertIn("Added to 'AAPL': 15 held", again)
            self.assertIn("AAPL — 15 held", listed)
            self.assertIn("value 3,000.00", listed)

    def test_remove_and_unknown_remove(self):
        with _TempMoney():
            _budget.portfolio_tracker(
                action="add", symbol="AAPL", quantity=10, buy_price=150)
            removed = _budget.portfolio_tracker(
                action="remove", symbol="aapl")
            gone = _budget.portfolio_tracker(
                action="remove", symbol="AAPL")
            self.assertIn("Removed 'AAPL'", removed)
            self.assertIn("There's no holding called 'AAPL'", gone)

    def test_empty_list_and_total(self):
        with _TempMoney():
            self.assertIn("No holdings",
                          _budget.portfolio_tracker(action="list"))
            self.assertIn("No holdings",
                          _budget.portfolio_tracker(action="total"))

    def test_bad_quantity_and_bad_action(self):
        with _TempMoney():
            self.assertIn("more than zero",
                          _budget.portfolio_tracker(
                              action="add", symbol="AAPL", quantity=0))
            self.assertIn("Portfolio actions are",
                          _budget.portfolio_tracker(action="hold"))

    def test_broken_holding_counted_not_fatal(self):
        with _TempMoney() as tmp:
            tmp.store.save_fact("portfolio", "BAD", "not-json{")
            entries, broken = _budget._load_portfolio()
            self.assertEqual((entries, broken), ([], 1))


class TestRenewals(unittest.TestCase):
    """Item 27: subscription renewal dates + warnings."""

    def test_next_renewal_clamps_rolls_rejects(self):
        nxt = _budget._next_renewal
        self.assertEqual(nxt(31, datetime.date(2026, 2, 15)),
                         datetime.date(2026, 2, 28))
        self.assertEqual(nxt(5, datetime.date(2026, 11, 22)),
                         datetime.date(2026, 12, 5))
        self.assertEqual(nxt(25, datetime.date(2026, 11, 22)),
                         datetime.date(2026, 11, 25))
        self.assertEqual(nxt(22, datetime.date(2026, 11, 22)),
                         datetime.date(2026, 11, 22))
        self.assertIsNone(nxt(0, datetime.date(2026, 11, 22)))
        self.assertIsNone(nxt(32, datetime.date(2026, 11, 22)))
        self.assertIsNone(nxt("xx", datetime.date(2026, 11, 22)))

    def test_add_with_renewal_day_stores_json_list_shows_date(self):
        with _TempMoney() as tmp:
            today = datetime.date.today()
            day = today.day + 3
            if day > calendar.monthrange(today.year, today.month)[1]:
                day = today.day
            added = _budget.subscription_audit(
                action="add", name="Netflix", monthly=15,
                renewal_day=day)
            nxt = _budget._next_renewal(day, today)
            self.assertIn("Renews " + nxt.isoformat(), added)
            stored = tmp.store.get_all_facts()
            value = [f["value"] for f in stored
                     if f["category"] == "subscriptions"][0]
            self.assertEqual(json.loads(value),
                             {"monthly": 15.0, "renewal_day": day})
            listed = _budget.subscription_audit(action="list")
            self.assertIn("renews " + nxt.isoformat(), listed)

    def test_invalid_renewal_day_refused(self):
        with _TempMoney():
            self.assertIn("1 to 31",
                          _budget.subscription_audit(
                              action="add", name="X", monthly=5,
                              renewal_day=32))
            self.assertIn("1 to 31",
                          _budget.subscription_audit(
                              action="add", name="X", monthly=5,
                              renewal_day=-5))
            # renewal_day 0 is the default "no day given": the
            # add succeeds and carries no renewal date.
            added = _budget.subscription_audit(
                action="add", name="X", monthly=5, renewal_day=0)
            self.assertIn("Added 'X'", added)
            self.assertNotIn("Renews", added)

    def test_legacy_plain_number_still_reads(self):
        with _TempMoney() as tmp:
            tmp.store.save_fact("subscriptions", "OldMag", "9.99")
            entries, broken = _budget._load_subscriptions()
            self.assertEqual(broken, 0)
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]["monthly"], 9.99)
            self.assertIsNone(entries[0]["renewal_day"])
            self.assertNotIn(
                "renews",
                _budget.subscription_audit(action="list"))

    def test_renewal_alert_fires_once_in_window(self):
        with _TempMoney():
            today = datetime.date.today()
            day = today.day + 3
            if day > calendar.monthrange(today.year, today.month)[1]:
                day = today.day
            _budget.subscription_audit(
                action="add", name="Netflix", monthly=15,
                renewal_day=day)
            first = _ma.check_money_alerts()
            second = _ma.check_money_alerts()
            self.assertIn("Renewal alert", first)
            self.assertIn("Netflix", first)
            self.assertTrue(second.startswith("No money alerts"))


class TestBriefing(unittest.TestCase):
    """The morning briefing's money section."""

    def _now(self):
        return datetime.datetime(2026, 11, 22, 8, 0, tzinfo=_TZ)

    def test_section_appears_with_lines_absent_without(self):
        report = {"scope_note": "", "partial": False}
        with_lines = _mb.render_morning_briefing(
            self._now(), [], report,
            money_lines=["Budget alert — 'X' is OVER."])
        without = _mb.render_morning_briefing(self._now(), [], report)
        self.assertIn("Money alerts:", with_lines)
        self.assertIn("Budget alert", with_lines)
        self.assertNotIn("Money alerts", without)

    def test_section_sits_with_events_too(self):
        report = {"scope_note": "", "partial": False}
        event = {"summary": "Dentist",
                 "start": {"dateTime": "2026-11-22T10:00:00+05:30"},
                 "end": {"dateTime": "2026-11-22T11:00:00+05:30"}}
        out = _mb.render_morning_briefing(
            self._now(), [event], report,
            money_lines=["Budget alert — 'X' is OVER."])
        self.assertIn("Dentist", out)
        self.assertIn("Money alerts:", out)

    def test_handler_passes_standing_alerts(self):
        with _TempMoney() as tmp:
            tmp.store.save_fact("envelopes", "Groceries",
                                _envelope("Groceries", 100, 150))
            old = _mb.todays_schedule_data
            try:
                _mb.todays_schedule_data = lambda: {
                    "ok": True, "events": [],
                    "report": {"scope_note": "", "partial": False}}
                out = _mb.get_morning_briefing()
            finally:
                _mb.todays_schedule_data = old
            self.assertIn("Money alerts:", out)
            self.assertIn("Groceries", out)
            self.assertIn("OVER budget", out)

    def test_handler_survives_money_failure(self):
        def _boom(now=None):
            raise RuntimeError("boom")

        old = _mb.todays_schedule_data
        old_lines = _ma.money_alert_lines_for_briefing
        try:
            _mb.todays_schedule_data = lambda: {
                "ok": True, "events": [],
                "report": {"scope_note": "", "partial": False}}
            _ma.money_alert_lines_for_briefing = _boom
            out = _mb.get_morning_briefing()
        finally:
            _mb.todays_schedule_data = old
            _ma.money_alert_lines_for_briefing = old_lines
        self.assertIn("Money alerts couldn't be read just now.", out)


class TestCensus(unittest.TestCase):
    """Census pins for the batch."""

    @classmethod
    def setUpClass(cls):
        cls.decls = {d["name"]: d for d in tools.get_declarations()}
        doc = (_TREE / "TOOLS_LOOPHOLES_AUDIT.md").read_text(
            encoding="utf-8")
        cls.totals = json.loads(re.search(
            r"AUDIT-TOTALS:\s*(\{[^}]*\})", doc).group(1))
        cls.counts = json.loads(re.search(
            r"AUDIT-COUNTS:\s*(\{[^}]*\})", doc).group(1))
        section_2c = doc[doc.index("## 2c."):doc.index("## 3.")]
        cls.rows_2c = re.findall(r"^\| `([a-z0-9_]+)` \|",
                                 section_2c, re.M)

    def test_totals(self):
        self.assertEqual(
            (self.totals["total"], self.totals["read"],
             self.totals["effectful"], self.totals["confirm_gated"],
             self.totals["already_verified_in_handler"]),
            (TOOL_COUNT, READ_COUNT, EFFECTFUL_COUNT, CONFIRM_COUNT, 422))  #Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930; 452 -> 493; 416 -> 437; 230 -> 261; 380 -> 421 # Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892, 808 -> 933 — NG-1 + NG-3; Pin sweep (2026-12-06): already_verified_in_handler 421 -> 422 — NG-3 creative_rights_update: SQLite rowcount verifies the write inside the handler

    def test_params_grouped_closed(self):
        total_params = sum(
            len(d.get("parameters", {}).get("properties", {}))
            for d in self.decls.values())
        grouped = sum(len(v) for v in GROUP_MEMBERS.values())
        closed = sum(
            1 for d in self.decls.values()
            if d.get("parameters", {}).get("additionalProperties")
            is False)
        self.assertEqual(total_params, PARAM_COUNT)  #Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 2348 -> 2351 — 3 new props (provider on get_spend_meter, test_provider_key, delete_api_key); Wave 2 wiring fix (2026-12-06): 2337 -> 2348 — stop_goal (1 prop; re-bases the stale 2337 pin, live was 2347 at the 421f0a9 merge); Pin sweep (2026-12-06): 2351 -> 2461; Pin sweep (2026-12-10): 2466 -> 2468 — file_control gains content (Bug 6 drift, present at 8917334) + open_path gains confirm (audit batch)
        self.assertEqual(grouped, GROUPED_COUNT)  #Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; UI Phase 2 (2026-11-25): grouped 769 -> 772 — click_anywhere + 2 plugin tools join the catalogue; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; Pin sweep (2026-12-06): 868 -> 930; Pin sweep (2026-12-10): 933 -> 934 — check_update_download_progress grouped under Built-in
        self.assertEqual(closed, CLOSED_SCHEMA_COUNT)  #Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7/B-14 (2026-12-04): census 775/2134/388/387/171 -> 775/2137/388/387/172 — mic_control joins the confirm gate (free -> confirm); mic_control + set_process_priority + firewall_control gain a confirm schema property (in-handler confirm checks; firewall_control's schema lived in a different file and was missed in 3a18cfc, fixed in the follow-up); Phase 10d (2026-12-04): census 775/2137/388/387/172 -> 779/2162/388/391/172; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 862 -> 867 — 5 new tools, all closed schemas; Wave 2 wiring fix (2026-12-06): 861 -> 862 — stop_goal; Pin sweep (2026-12-06): 867 -> 929; Pin sweep (2026-12-10): 932 -> 933 — check_update_download_progress has a closed schema

    def test_section_2c_rows_labels_productivity(self):
        self.assertEqual(len(self.rows_2c), EFFECTFUL_COUNT)  #Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 18 §5e (2026-12-05): census 779/2162/388/391/172 -> 780/2165/388/392/173 — my_data added (T2, confirm-gated, effectful, 3 props); Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): §2c rows 393 -> 394 (one row for fix_pc, A9-measure); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): §2c rows 394 -> 395 (one row for index_photos, A4-filestat); Wave 3 load-bearing merge (2026-12-05): §2c rows 395 -> 400 (five rows: reflex_game, phone_link_call, resume_task, resume_goal, forget_lesson); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 450 -> 452 — delete_api_key + disconnect_google (2 new effectful); Wave 2 wiring fix (2026-12-06): 449 -> 450 — stop_goal; Pin sweep (2026-12-06): 452 -> 493; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        self.assertEqual(len(set(self.rows_2c)), EFFECTFUL_COUNT)  #Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 18 §5e (2026-12-05): census 779/2162/388/391/172 -> 780/2165/388/392/173 — my_data added (T2, confirm-gated, effectful, 3 props); Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): §2c rows 393 -> 394 (one row for fix_pc, A9-measure); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): §2c rows 394 -> 395 (one row for index_photos, A4-filestat); Wave 3 load-bearing merge (2026-12-05): §2c rows 395 -> 400 (five rows: reflex_game, phone_link_call, resume_task, resume_goal, forget_lesson); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 3c wiring fix (2026-12-06): 450 -> 452 — delete_api_key + disconnect_google (2 new effectful); Wave 2 wiring fix (2026-12-06): 449 -> 450 — stop_goal; Pin sweep (2026-12-06): 452 -> 493; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3
        self.assertEqual(len(_labels.TOOL_FRIENDLY_NAMES), 835)  # Wave 3c wiring fix (2026-12-06): 787 -> 792 — 5 new friendly names; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): tool labels 706 -> 709 (summarise_meeting_recording, summarise_youtube_video, fix_pc); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): tool labels 709 -> 710 (index_photos); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # Wave 2 wiring fix (2026-12-06): 786 -> 787 — stop_goal; Pin sweep (2026-12-06): 792 -> 831; Pin sweep (2026-12-10): 834 -> 835 — check_update_download_progress has a friendly label
        self.assertEqual(self.counts.get("productivity"), 184)  # INTENTIONAL — Wave 2 wiring fix (2026-12-06): productivity 164 -> 169 — stop_goal; Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3)  #Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Wave 3 load-bearing merge (2026-12-05): productivity 152 -> 157 (resume_task, resume_goal, list_interrupted, list_lessons, forget_lesson); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Pin sweep (2026-12-06): 169 -> 184

    def test_profiles(self):
        from core.funnel import tool_profiles as profiles  # noqa: E402
        self.assertEqual(
            len(profiles.profile_declarations(tools, "desktop")), DESKTOP_OFFERED_COUNT)  # Run #35 Bug 2 (2026-12-09): 76 -> 86 -> 110 (full-crack close); Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169
        self.assertEqual(
            len(profiles.profile_declarations(tools, "assistant")), ASSISTANT_OFFERED_COUNT)


if __name__ == "__main__":
    unittest.main()
