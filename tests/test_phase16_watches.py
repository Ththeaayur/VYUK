"""Phase 16, item 16b — watching and alerting (tests).

One alert per episode, re-arm on clear (or after one quiet
hour for a file/page that keeps changing), quiet hours held
for the morning digest, muted watches record without
alerting, a failed check says it cannot evaluate, web kinds
run on the slow 15-minute poll with at most one check per
tick. All evidence here is synthetic and runs on this PC.
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import core.confirm_gate as confirm_gate
from core import skills_web_watch as ww
from core.funnel.tool_classification import classify_call, tool_tier
from core.funnel.tools_gate import _needs_confirmation
from core.funnel.tools_registry import tools

T0 = datetime(2026, 12, 5, 10, 0, 0)  # a Saturday, 10:00 — daylight


def _call(action, **kwargs):
    """One funnel call, the way a voice command makes it — with
    the always-yes confirm handler on, the way the 16e tests
    drive confirm-gated tools. The free-read proof (list/status
    need no handler) lives in test_add_without_confirm_handler."""
    confirm_gate.register_handler(lambda n, s: True)
    try:
        return _result(tools.execute("watch", {"action": action,
                                               **kwargs}))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    """Unwrap the funnel envelope: a handler success carries its
    return in 'result'; a handler refusal ('I can't…' string)
    arrives as status 'refused' with the message."""
    if payload.get("status") == "refused":
        return {"ok": False, "message": payload.get("message", "")}
    assert payload.get("status") == "success", payload
    result = payload.get("result")
    if isinstance(result, dict):
        return result
    return {"ok": True, "message": str(result)}


class _TmpData(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self._config = mock.patch(
            "core.config.DATA_DIR", str(self.data_dir))
        self._config.start()
        self.addCleanup(self._config.stop)
        # The audit chain is bound to its own directory; point it
        # at the temp dir so the reply-watch ledger writes land
        # somewhere harmless.
        import core.audit_chain as _chain
        _chain.configure(data_dir=str(self.data_dir))
        self.addCleanup(_chain.reset_configuration)

    def tearDown(self):
        self.tmp.cleanup()


def _price_page(amount):
    return ("<html><body><p>Flight to Goa %s total</p></body></html>"
            % amount).encode("utf-8")


def _fake_fetch(pages):
    """pages: list of bodies to return in order; repeats the last."""
    state = {"i": 0}

    def _fetch(url, cap=None):
        idx = min(state["i"], len(pages) - 1)
        state["i"] += 1
        return (pages[idx], None, None)

    return _fetch


def _watches():
    return ww._load_watch_store().get("watches") or []


def _save(watches):
    store = ww._load_watch_store()
    store["watches"] = watches
    ww._save_watch_store(store)


def _make_due():
    """Web watches created at real-now are not due until real-now
    + 15 min; polls in these tests run at T0-based times, so
    move every watch's next check to T0."""
    watches = _watches()
    for watch in watches:
        watch["next_web_check"] = ww._iso(T0)
    _save(watches)


class TestCreate(_TmpData):
    def test_create_file_watch(self):
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        out = _call("add", kind="file_changed",
                    target=str(target))
        self.assertTrue(out.get("ok"), out)
        self.assertIn("Watching", out["message"])
        self.assertEqual(len(_watches()), 1)

    def test_create_file_watch_missing_file_refuses(self):
        out = _call("add", kind="file_changed",
                    target=str(self.data_dir / "nope.txt"))
        self.assertFalse(out.get("ok"), out)
        self.assertIn("isn't there", out["message"])
        self.assertEqual(_watches(), [])

    def test_create_price_watch(self):
        with mock.patch.object(ww, "_fetch",
                               _fake_fetch([_price_page("$8,500.00")])):
            out = _call("add", kind="price_below",
                        url="https://example.com/flight",
                        price=8000)
        self.assertTrue(out.get("ok"), out)
        self.assertIn("8,500", out["message"])
        self.assertIn("8,000", out["message"])
        watch = _watches()[0]
        self.assertEqual(watch["state"], "armed")
        self.assertEqual(watch["last_value"]["price"], 8500.0)

    def test_create_price_watch_no_price_on_page_refuses(self):
        with mock.patch.object(ww, "_fetch",
                               _fake_fetch([b"<html><body>no "
                                           b"numbers here</body></html>"])):
            out = _call("add", kind="price_below",
                        url="https://example.com/flight",
                        price=8000)
        self.assertFalse(out.get("ok"), out)
        self.assertIn("no price found", out["message"])
        self.assertEqual(_watches(), [])

    def test_create_page_watch(self):
        body = (b"<html><head><title>News</title></head><body>"
                b"<h1>Headline one</h1>"
                b"<p>First paragraph text here.</p></body></html>")
        with mock.patch.object(ww, "_fetch",
                               _fake_fetch([body])):
            out = _call("add", kind="page_changed",
                        url="https://example.com/news")
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(_watches()[0]["state"], "armed")

    def test_create_local_kinds(self):
        for kind in ("download_done", "battery_low", "back_online"):
            out = _call("add", kind=kind)
            self.assertTrue(out.get("ok"), out)
        self.assertEqual(len(_watches()), 3)

    def test_create_reply_email_watch(self):
        def _contacts():
            return ([{"person": "Mum",
                      "detail": "email: mum@example.com"}], 0)

        checker = mock.Mock(return_value=(False, None))
        out = _call("add", kind="reply_from", person="Mum",
                    channel="email")
        # The tool resolves the email through the contact loader;
        # patch it on the module for this call.
        self.assertFalse(out.get("ok"), out)  # no loader yet: asks
        with mock.patch("core.skills_admin_schedules._load_contacts", _contacts), \
                mock.patch.object(ww, "_check_mail_once",
                                  lambda email, since, checker=None:
                                  (False, None)):
            out = _call("add", kind="reply_from", person="Mum",
                        channel="email")
        self.assertTrue(out.get("ok"), out)
        watch = _watches()[0]
        self.assertEqual(watch["email"], "mum@example.com")
        self.assertEqual(watch["state"], "armed")

    def test_create_reply_email_without_address_refuses(self):
        with mock.patch("core.skills_admin_schedules._load_contacts", lambda: []):
            out = _call("add", kind="reply_from", person="Mum",
                        channel="email")
        self.assertFalse(out.get("ok"), out)
        self.assertIn("don't have an email", out["message"])

    def test_create_reply_whatsapp_waits(self):
        out = _call("add", kind="reply_from", person="Mum",
                    channel="whatsapp")
        self.assertTrue(out.get("ok"), out)
        watch = _watches()[0]
        self.assertEqual(watch["state"], "waiting_on_phase14")
        self.assertIn("can't start yet", out["message"])

    def test_create_unknown_kind_lists_what_it_can_watch(self):
        out = _call("add", kind="laundry_done")
        self.assertIn("I can watch for", out["message"])
        self.assertEqual(_watches(), [])


class TestFileEpisode(_TmpData):
    def setUp(self):
        super().setUp()
        self.target = self.data_dir / "notes.txt"
        self.target.write_text("first", encoding="utf-8")
        self._poll = lambda now: ww.poll_watches(now)

    def _edit(self, text):
        self.target.write_text(text, encoding="utf-8")

    def test_file_fire_once_no_refire_rearm_after_quiet_hour(self):
        _call("add", kind="file_changed", target=str(self.target))
        self.assertEqual(self._poll(T0)["alerts"], [])
        # First change fires.
        self._edit("second")
        alerts = self._poll(T0 + timedelta(minutes=1))["alerts"]
        self.assertEqual(len(alerts), 1)
        self.assertIn("changed", alerts[0][1])
        # Same state on the next poll: no second alert.
        self.assertEqual(
            self._poll(T0 + timedelta(minutes=2))["alerts"], [])
        # A second change inside the episode: silence.
        self._edit("third")
        self.assertEqual(
            self._poll(T0 + timedelta(minutes=3))["alerts"], [])
        # Still inside the hour: silence.
        self.assertEqual(
            self._poll(T0 + timedelta(minutes=59))["alerts"], [])
        # One quiet hour after the last change: re-armed, still
        # silent (the re-arm must not re-alert for the old change).
        result = self._poll(T0 + timedelta(minutes=64))
        self.assertEqual(result["alerts"], [])
        self.assertEqual(_watches()[0]["state"], "armed")
        # A NEW change after the re-arm fires again.
        self._edit("fourth")
        alerts = self._poll(T0 + timedelta(minutes=65))["alerts"]
        self.assertEqual(len(alerts), 1)

    def test_file_condition_clears_rearms(self):
        _call("add", kind="file_changed", target=str(self.target))
        baseline_stat = os.stat(self.target)
        self._edit("second")
        self._poll(T0 + timedelta(minutes=1))
        self.assertEqual(_watches()[0]["state"], "fired")
        # Put the file back to its baseline content AND mtime:
        # the condition clears, so the watch re-arms at once.
        self._edit("first")
        os.utime(self.target, ns=(baseline_stat.st_mtime_ns,
                                  baseline_stat.st_mtime_ns))
        self._poll(T0 + timedelta(minutes=2))
        self.assertEqual(_watches()[0]["state"], "armed")
        # A change after the re-arm fires again.
        self._edit("third")
        alerts = self._poll(T0 + timedelta(minutes=3))["alerts"]
        self.assertEqual(len(alerts), 1)


class TestPriceEpisode(_TmpData):
    def test_price_fire_once_rearm_on_rise(self):
        fetch = _fake_fetch([_price_page("$8,500.00")])
        with mock.patch.object(ww, "_fetch", fetch):
            _call("add", kind="price_below",
                  url="https://example.com/flight", price=8000)
        _make_due()
        # Above target on the first poll: silence.
        result = ww.poll_watches(T0 + timedelta(minutes=16))
        self.assertEqual(result["alerts"], [])
        # Drops below: one alert.
        with mock.patch.object(
                ww, "_fetch",
                _fake_fetch([_price_page("$7,500.00")])):
            result = ww.poll_watches(T0 + timedelta(minutes=32))
        self.assertEqual(len(result["alerts"]), 1)
        self.assertIn("7,500", result["alerts"][0][1])
        # Still below on the next poll: no second alert.
        with mock.patch.object(
                ww, "_fetch",
                _fake_fetch([_price_page("$7,400.00")])):
            result = ww.poll_watches(T0 + timedelta(minutes=48))
        self.assertEqual(result["alerts"], [])
        # Rises above: re-armed, silent.
        with mock.patch.object(
                ww, "_fetch",
                _fake_fetch([_price_page("$8,500.00")])):
            result = ww.poll_watches(T0 + timedelta(minutes=64))
        self.assertEqual(result["alerts"], [])
        self.assertEqual(_watches()[0]["state"], "armed")
        # Drops again: fires again.
        with mock.patch.object(
                ww, "_fetch",
                _fake_fetch([_price_page("$7,900.00")])):
            result = ww.poll_watches(T0 + timedelta(minutes=80))
        self.assertEqual(len(result["alerts"]), 1)

    def test_web_stagger_one_check_per_poll(self):
        fetch = _fake_fetch([_price_page("$8,500.00")])
        with mock.patch.object(ww, "_fetch", fetch):
            _call("add", kind="price_below",
                  url="https://example.com/a", price=8000)
            _call("add", kind="price_below",
                  url="https://example.com/b", price=8000)
        calls = []

        def _counting(url, cap=None):
            calls.append(url)
            return (_price_page("$7,500.00"), None, None)

        _make_due()
        with mock.patch.object(ww, "_fetch", _counting):
            result = ww.poll_watches(T0 + timedelta(minutes=16))
        self.assertEqual(len(calls), 1)  # only the oldest due
        self.assertEqual(len(result["alerts"]), 1)
        with mock.patch.object(ww, "_fetch", _counting):
            result = ww.poll_watches(T0 + timedelta(minutes=16))
        self.assertEqual(len(calls), 2)  # the second one next
        self.assertEqual(len(result["alerts"]), 1)


class TestPageEpisode(_TmpData):
    def _body(self, headline):
        return ("<html><head><title>News</title></head><body>"
                "<h1>%s</h1>"
                "<p>First paragraph text here.</p></body></html>"
                % headline).encode("utf-8")

    def test_page_change_fires_with_new_lines(self):
        with mock.patch.object(ww, "_fetch",
                               _fake_fetch([self._body("Headline one")])):
            _call("add", kind="page_changed",
                  url="https://example.com/news")
        _make_due()
        with mock.patch.object(
                ww, "_fetch",
                _fake_fetch([self._body("Headline two")])):
            result = ww.poll_watches(T0 + timedelta(minutes=16))
        self.assertEqual(len(result["alerts"]), 1)
        self.assertIn("Headline two", result["alerts"][0][1])


class TestReplyWatch(_TmpData):
    def test_reply_email_fires_once(self):
        with mock.patch(
                "core.skills_admin_schedules._load_contacts",
                lambda: ([{"person": "Mum",
                           "detail": "email: mum@example.com"}], 0)), \
                mock.patch.object(
                    ww, "_check_mail_once",
                    lambda email, since, checker=None: (False, None)):
            _call("add", kind="reply_from", person="Mum",
                  channel="email")
        # No reply yet: silence.
        _make_due()
        with mock.patch.object(
                ww, "_check_mail_once",
                lambda email, since, checker=None: (False, None)):
            result = ww.poll_watches(T0 + timedelta(minutes=16))
        self.assertEqual(result["alerts"], [])
        # A reply arrives: one alert, naming the person.
        with mock.patch.object(
                ww, "_check_mail_once",
                lambda email, since, checker=None: (True, None)):
            result = ww.poll_watches(T0 + timedelta(minutes=32))
        self.assertEqual(len(result["alerts"]), 1)
        self.assertIn("Mum", result["alerts"][0][1])
        # Still replied: no second alert.
        with mock.patch.object(
                ww, "_check_mail_once",
                lambda email, since, checker=None: (True, None)):
            result = ww.poll_watches(T0 + timedelta(minutes=48))
        self.assertEqual(result["alerts"], [])

    def test_reply_whatsapp_evaluates_nothing(self):
        checker = mock.Mock(side_effect=AssertionError("no mail call"))
        _call("add", kind="reply_from", person="Mum",
              channel="whatsapp")
        _make_due()
        with mock.patch.object(ww, "_fetch", checker), \
                mock.patch.object(ww, "_check_mail_once", checker):
            result = ww.poll_watches(T0 + timedelta(minutes=16))
        self.assertEqual(result["alerts"], [])
        self.assertEqual(_watches()[0]["state"],
                         "waiting_on_phase14")

    def test_reply_watch_is_ledgered(self):
        with mock.patch(
                "core.skills_admin_schedules._load_contacts",
                lambda: ([{"person": "Mum",
                           "detail": "email: mum@example.com"}], 0)), \
                mock.patch.object(
                    ww, "_check_mail_once",
                    lambda email, since, checker=None: (False, None)):
            _call("add", kind="reply_from", person="Mum",
                  channel="email")
        chain = self.data_dir / "records.jsonl"
        self.assertTrue(chain.exists())
        self.assertIn('"kind":"privacy"', chain.read_text())
        self.assertIn('"action":"created"', chain.read_text())


class TestQuietHours(_TmpData):
    def test_non_urgent_held_for_digest(self):
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        _call("add", kind="file_changed", target=str(target))
        target.write_text("second", encoding="utf-8")
        night = datetime(2026, 12, 5, 23, 0, 0)
        result = ww.poll_watches(night)
        self.assertEqual(result["alerts"], [])
        watch = _watches()[0]
        self.assertEqual(watch["state"], "held")
        self.assertIn("changed", watch["held"]["message"])
        # The morning tick delivers the digest once.
        morning = datetime(2026, 12, 6, 8, 30, 0)
        result = ww.poll_watches(morning)
        self.assertEqual(len(result["digest"]), 1)
        self.assertEqual(result["alerts"], [])
        ww.mark_digest_delivered(morning.date().isoformat())
        watch = _watches()[0]
        self.assertEqual(watch["state"], "fired")
        # The next morning has nothing left to deliver.
        result = ww.poll_watches(datetime(2026, 12, 7, 8, 30, 0))
        self.assertIsNone(result["digest"])

    def test_urgent_fires_through_quiet_hours(self):
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        _call("add", kind="file_changed", target=str(target),
              urgent=True)
        target.write_text("second", encoding="utf-8")
        result = ww.poll_watches(datetime(2026, 12, 5, 23, 0, 0))
        self.assertEqual(len(result["alerts"]), 1)
        self.assertEqual(_watches()[0]["state"], "fired")


class TestMuteAndRemove(_TmpData):
    def test_muted_records_without_alerting(self):
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        _call("add", kind="file_changed", target=str(target))
        out = _call("mute", match="notes")
        self.assertTrue(out.get("ok"), out)
        target.write_text("second", encoding="utf-8")
        result = ww.poll_watches(T0 + timedelta(minutes=1))
        self.assertEqual(result["alerts"], [])
        watch = _watches()[0]
        self.assertEqual(watch["state"], "fired")
        self.assertEqual(watch["fire_count"], 1)
        self.assertTrue(watch["muted"])
        # Status says what happened, without alerting.
        out = _call("status")
        self.assertIn("fired", out["message"])

    def test_remove_by_name(self):
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        _call("add", kind="file_changed", target=str(target))
        out = _call("remove", match="notes")
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(_watches(), [])

    def test_remove_all(self):
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        _call("add", kind="file_changed", target=str(target))
        _call("add", kind="battery_low")
        out = _call("remove", match="all")
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(_watches(), [])


class TestCannotEvaluate(_TmpData):
    def test_failed_check_notices_once_then_recovers(self):
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        _call("add", kind="file_changed", target=str(target))
        baseline_stat = os.stat(target)
        target.unlink()
        result = ww.poll_watches(T0 + timedelta(minutes=1))
        self.assertEqual(len(result["notices"]), 1)
        self.assertIn("can't check", result["notices"][0][1])
        self.assertEqual(_watches()[0]["state"],
                         "cannot_evaluate")
        # Still broken: no second notice.
        result = ww.poll_watches(T0 + timedelta(minutes=2))
        self.assertEqual(result["notices"], [])
        # Restored with the same content and mtime: recovery notice,
        # no alert (nothing changed against the baseline).
        target.write_text("first", encoding="utf-8")
        os.utime(target, ns=(baseline_stat.st_mtime_ns,
                             baseline_stat.st_mtime_ns))
        result = ww.poll_watches(T0 + timedelta(minutes=3))
        self.assertEqual(len(result["notices"]), 1)
        self.assertIn("can be checked again",
                      result["notices"][0][1])
        self.assertEqual(_watches()[0]["state"], "armed")
        self.assertEqual(result["alerts"], [])


class TestVoice(_TmpData):
    def setUp(self):
        super().setUp()
        confirm_gate.register_handler(lambda n, s: True)
        self.addCleanup(confirm_gate.clear_handler)

    def test_list_is_a_read(self):
        verdict = classify_call("watch", {"action": "list"})
        self.assertTrue(verdict.is_read)
        self.assertFalse(verdict.needs_confirmation)
        verdict = classify_call("watch", {"action": "status"})
        self.assertTrue(verdict.is_read)
        self.assertFalse(verdict.needs_confirmation)
        self.assertFalse(_needs_confirmation("watch",
                                            {"action": "list"}))
        self.assertFalse(_needs_confirmation("watch",
                                            {"action": "status"}))

    def test_add_is_confirm_gated(self):
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        verdict = classify_call("watch", {"action": "add"})
        self.assertFalse(verdict.is_read)
        self.assertTrue(verdict.needs_confirmation)
        self.assertEqual(tool_tier("watch", {"action": "add"})[0],
                         "T2")
        # With the always-yes handler it creates; the handler is
        # the funnel's confirm path, exercised through the tool.
        result = _call("add", kind="file_changed",
                       target=str(target))
        self.assertTrue(result.get("ok"), result)
        # And a voice list reaches the watch.
        result = _call("list")
        self.assertTrue(result.get("ok"), result)
        self.assertIn("notes", result["message"])

    def test_add_without_confirm_handler_refuses(self):
        confirm_gate.clear_handler()
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        payload = tools.execute(
            "watch", {"action": "add", "kind": "file_changed",
                      "target": str(target)})
        self.assertEqual(payload.get("status"), "refused")
        self.assertEqual(payload.get("kind"), "not_confirmed")
        self.assertIn("confirm", payload["message"].lower())
        self.assertEqual(_watches(), [])


class TestWatcherHook(_TmpData):
    def test_engine_tick_emits_watch_alert_once(self):
        from core.watchers import WatcherEngine
        target = self.data_dir / "notes.txt"
        target.write_text("first", encoding="utf-8")
        _call("add", kind="file_changed", target=str(target))
        target.write_text("second", encoding="utf-8")
        seen = []

        def _on_event(kind, message):
            seen.append((kind, message))

        engine = WatcherEngine(
            _on_event,
            probes={"battery": lambda: (90, True),
                    "downloads": lambda: {},
                    "network": lambda: True},
            now_fn=lambda: T0)
        # Only the probes the user-watch poller needs; every other
        # probe returns None through _probe's fail-closed path.
        engine._probes = {"battery": lambda: (90, True),
                          "downloads": lambda: {},
                          "network": lambda: True}
        engine.tick()
        watch_events = [m for k, m in seen if k == "watch"]
        self.assertEqual(len(watch_events), 1)
        self.assertIn("changed", watch_events[0])
        # A second tick: the episode rule holds — no re-alert.
        seen.clear()
        engine.tick()
        self.assertEqual([m for k, m in seen if k == "watch"], [])


class TestTimings(_TmpData):
    def test_poll_twenty_file_watches(self):
        import time as _time
        for i in range(20):
            target = self.data_dir / ("notes-%d.txt" % i)
            target.write_text("first", encoding="utf-8")
            _call("add", kind="file_changed", target=str(target))
        start = _time.perf_counter()
        result = ww.poll_watches(T0)
        elapsed_ms = (_time.perf_counter() - start) * 1000.0
        self.assertEqual(result["alerts"], [])
        # MEASURED on this Linux headless box, synthetic data:
        # 20 local watches in one poll must stay well under a
        # second (each check is one os.stat).
        print("MEASURED poll 20 file watches: %.2f ms" % elapsed_ms)
        self.assertLess(elapsed_ms, 1000.0)


if __name__ == "__main__":
    unittest.main()
