"""Phone Link calling — Build Phase 8 (build plan §3).

Headless tests for ``core/phone_link.py``. Every test injects
a fake driver, fake contacts, and a fake call store, so nothing
here launches Phone Link, touches UIA, reads the registry, or
places a real call. The real-Windows leg (Phone Link paired,
a real call by name and by number, the refusal cases, end
call, the Calls page) is a field leg, owed, not this suite.
"""

import os
import pathlib
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import abuse_guard  # noqa: E402
from core import phone_link  # noqa: E402
from core.voice_agent import VoiceAgentStore  # noqa: E402


class _GuardIsolatedTestCase(unittest.TestCase):
    """Fresh abuse-guard counters per test: the rate limit is
    3 calls/hour/recipient, and this file places several calls to
    "Priya" — a shared counters file would trip the limit on the
    4th call and refuse a call the test expects to place."""

    def setUp(self):
        self._tmp = pathlib.Path(tempfile.mkdtemp(prefix="pl_test_"))
        self._orig_counters_path = abuse_guard.counters_path
        abuse_guard.counters_path = lambda: self._tmp / "counters.json"

    def tearDown(self):
        abuse_guard.counters_path = self._orig_counters_path


def _contacts():
    return [
        ("Priya", "phone: +91 98765 43210"),
        ("Mum", "phone: +44 7000 111111"),
        ("Mum", "email: mum@example.com"),
        ("Ravi", "phone: +91 11111 22222"),
        ("Ravi", "phone: +91 33333 44444"),
        ("NoPhone", "email: nophone@example.com"),
    ]


class _FakeStore:
    """Stand-in for VoiceAgentStore: captures record_call args."""

    def __init__(self):
        self.rows = []

    def record_call(self, direction, number, agent_id, started, ended,
                    outcome, transcript, disclosure=None):
        row = {"id": len(self.rows) + 1, "direction": direction,
               "number": number, "agent_id": agent_id,
               "started": started, "ended": ended, "outcome": outcome,
               "transcript": transcript, "disclosure": disclosure}
        self.rows.append(row)
        return row

    def update_call_end(self, call_id, ended, outcome=None, note=None):
        for row in self.rows:
            if row["id"] != call_id:
                continue
            if row["ended"] is not None:
                return None
            row["ended"] = ended
            if outcome is not None:
                row["outcome"] = outcome
            if note is not None:
                row["transcript"].append(
                    {"step": len(row["transcript"]), "kind": "ended",
                     "detail": note})
            return dict(row)
        return None

    def latest_open_phone_link_call(self):
        for row in reversed(self.rows):
            if (row["direction"] == "out"
                    and row["agent_id"] is None
                    and row["outcome"] == "phone-link"
                    and row["ended"] is None):
                return dict(row)
        return None

    def close(self):
        pass


class _FakeDriver(phone_link.PhoneLinkDriver):
    """Fake Phone Link state: every check and step scripted.

    ``call_state`` is the state read back AFTER the Call tap
    (the post-tap proof); ``initial_state`` is the state before
    any tap — "idle" by default, so a place attempt is not
    refused as already-on-a-call. An end test drives a driver
    whose call is already active, so it passes
    initial_state="in_call" explicitly.
    """

    def __init__(self, app=True, paired=True, bluetooth=True,
                 permission=True, call_state="in_call",
                 initial_state="idle"):
        self._app = app
        self._paired = paired
        self._bluetooth = bluetooth
        self._permission = permission
        self._call_state = call_state
        self._initial_state = initial_state
        self.launched = False
        self.calls_opened = False
        self.called = []
        self.end_tapped = False
        self._state_after_end = "idle"

    def app_present(self):
        return self._app, "fake"

    def phone_paired(self):
        return self._paired, "Fake Phone" if self._paired else "none"

    def bluetooth_on(self):
        return self._bluetooth, "fake"

    def calls_permission_on(self):
        return self._permission, "fake"

    def launch(self):
        self.launched = True
        return True, "fake launch"

    def open_calls(self):
        if self._paired is False:
            return False, "Phone Link is showing its pair-your-phone screen"
        self.calls_opened = True
        return True, "fake Calls tab"

    def search_and_call(self, number, name):
        self.called.append((number, name))
        self._tapped = True
        return True, "fake Call tap"

    def read_call_state(self):
        if self.end_tapped:
            return {"state": self._state_after_end, "detail": "fake"}
        if getattr(self, "_tapped", False):
            return {"state": self._call_state, "detail": "fake"}
        return {"state": self._initial_state, "detail": "fake"}

    def end_call(self):
        self.end_tapped = True
        return True, "fake End call tap"


def _place(target, driver=None, confirm=lambda: True, store=None):
    driver = driver if driver is not None else _FakeDriver()
    store = store if store is not None else _FakeStore()
    result = phone_link.place_phone_link_call(
        target, driver=driver, confirm=confirm,
        contacts_loader=_contacts, store=store)
    return result, driver, store


class TestMatcher(_GuardIsolatedTestCase):
    def test_call_on_my_phone(self):
        self.assertEqual(
            phone_link.matches_phone_link_call("call Priya on my phone"),
            "Priya")
        self.assertEqual(
            phone_link.matches_phone_link_call(
                "call +91 98765 43210 via Phone Link"),
            "+91 98765 43210")
        self.assertEqual(
            phone_link.matches_phone_link_call("phone link call Mum"),
            "Mum")

    def test_bare_call_does_not_match(self):
        # Without "on my phone" / "Phone Link" this is not a
        # Phone Link turn — it must fall through untouched.
        self.assertIsNone(phone_link.matches_phone_link_call("call Priya"))
        self.assertIsNone(phone_link.matches_phone_link_call("call mum"))
        self.assertIsNone(phone_link.matches_phone_link_call("hello"))

    def test_end_call_matcher(self):
        self.assertTrue(phone_link.matches_end_phone_link_call("end the call"))
        self.assertTrue(phone_link.matches_end_phone_link_call("hang up"))
        self.assertTrue(
            phone_link.matches_end_phone_link_call("end the phone link call"))
        self.assertFalse(phone_link.matches_end_phone_link_call("call Priya"))


class TestResolve(_GuardIsolatedTestCase):
    def test_exact_name_match(self):
        name, number, reason = phone_link.resolve_phone_link_target(
            "Priya", contacts_loader=_contacts)
        self.assertEqual((name, number, reason),
                         ("Priya", "919876543210", None))

    def test_name_case_insensitive(self):
        name, number, reason = phone_link.resolve_phone_link_target(
            "priya", contacts_loader=_contacts)
        self.assertEqual(number, "919876543210")

    def test_number_used_directly(self):
        name, number, reason = phone_link.resolve_phone_link_target(
            "+44 7000 111111", contacts_loader=_contacts)
        self.assertEqual(number, "447000111111")
        self.assertIsNone(reason)

    def test_unknown_name_honest_line(self):
        name, number, reason = phone_link.resolve_phone_link_target(
            "Zara", contacts_loader=_contacts)
        self.assertIsNone(number)
        self.assertIn("no contact called 'Zara'", reason)
        self.assertIn("contact_card", reason)

    def test_ambiguous_name_refuses_with_candidates(self):
        name, number, reason = phone_link.resolve_phone_link_target(
            "Ravi", contacts_loader=_contacts)
        self.assertIsNone(number)
        self.assertIn("more than one phone number", reason)
        self.assertIn("911111122222", reason)
        self.assertIn("913333344444", reason)
        self.assertIn("won't guess", reason)

    def test_name_with_no_phone_refuses(self):
        name, number, reason = phone_link.resolve_phone_link_target(
            "NoPhone", contacts_loader=_contacts)
        self.assertIsNone(number)
        self.assertIn("no phone number on file", reason)

    def test_empty_target(self):
        _n, _num, reason = phone_link.resolve_phone_link_target(
            "  ", contacts_loader=_contacts)
        self.assertIn("needed", reason)


class TestPreconditions(_GuardIsolatedTestCase):
    def test_all_ok(self):
        checks = phone_link.check_phone_link_preconditions(_FakeDriver())
        self.assertTrue(all(c["status"] == "ok" for c in checks))
        self.assertEqual(len(checks), 4)

    def test_each_failure_names_its_fix(self):
        cases = (
            ({"app": False}, "app_present", "Microsoft Store"),
            ({"paired": False}, "phone_paired", "pair your phone"),
            ({"bluetooth": False}, "bluetooth_on", "Bluetooth"),
            ({"permission": False}, "calls_permission", "allow calls"),
        )
        for kwargs, key, fix_word in cases:
            with self.subTest(key=key):
                checks = phone_link.check_phone_link_preconditions(
                    _FakeDriver(**kwargs))
                failed = [c for c in checks if c["check"] == key]
                self.assertEqual(len(failed), 1)
                self.assertEqual(failed[0]["status"], "fail")
                self.assertIn(fix_word, failed[0]["fix"])

    def test_failed_precondition_refuses_with_fix(self):
        result, driver, _store = _place(
            "Priya", driver=_FakeDriver(app=False))
        self.assertFalse(result["ok"])
        self.assertFalse(driver.launched)
        self.assertIn("Microsoft Store", result["message"])
        result, _driver, _store = _place(
            "Priya", driver=_FakeDriver(paired=False))
        self.assertIn("pair your phone", result["message"])
        result, _driver, _store = _place(
            "Priya", driver=_FakeDriver(bluetooth=False))
        self.assertIn("Bluetooth", result["message"])
        result, _driver, _store = _place(
            "Priya", driver=_FakeDriver(permission=False))
        self.assertIn("Calls permission on", result["message"])

    def test_unknown_check_does_not_block(self):
        # A driver that cannot read pairing (like the real one
        # before the app is open) still lets the attempt run —
        # the in-app read-back is the gate for those.
        driver = _FakeDriver()
        driver.phone_paired = lambda: (None, "cannot be read")
        driver.calls_permission_on = lambda: (None, "cannot be read")
        result, driver, _store = _place("Priya", driver=driver)
        self.assertTrue(result["ok"])
        self.assertIn("phone_paired", result["unknown_checks"])


class TestConfirmGate(_GuardIsolatedTestCase):
    def test_no_yes_no_call(self):
        result, driver, store = _place("Priya", confirm=lambda: False)
        self.assertFalse(result["ok"])
        self.assertFalse(driver.launched)
        self.assertEqual(driver.called, [])
        self.assertEqual(store.rows, [])
        self.assertIn("didn't confirm", result["message"])

    def test_confirm_exception_denies(self):
        def boom():
            raise RuntimeError("dialog broken")

        result, driver, _store = _place("Priya", confirm=boom)
        self.assertFalse(result["ok"])
        self.assertFalse(driver.launched)

    def test_yes_places_call(self):
        result, driver, _store = _place("Priya", confirm=lambda: True)
        self.assertTrue(result["ok"])
        self.assertTrue(driver.launched)
        self.assertEqual(driver.called, [("919876543210", "Priya")])


class TestCallVerification(_GuardIsolatedTestCase):
    def test_verified_call(self):
        result, _driver, store = _place(
            "Priya", driver=_FakeDriver(call_state="in_call"))
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])
        self.assertIn("Calling Priya", result["message"])
        self.assertIn("Phone Link", result["message"])

    def test_dialing_counts_as_verified(self):
        result, _d, _s = _place(
            "Priya", driver=_FakeDriver(call_state="dialing"))
        self.assertTrue(result["verified"])

    def test_unreadable_state_is_honest_not_claimed(self):
        result, _driver, store = _place(
            "Priya", driver=_FakeDriver(call_state="unknown"))
        self.assertFalse(result["ok"])
        self.assertFalse(result["verified"])
        self.assertIn("can't confirm the call started", result["message"])
        self.assertIn("check your phone", result["message"])
        self.assertNotIn("Calling Priya", result["message"])
        # Still logged, honestly marked.
        self.assertEqual(len(store.rows), 1)
        self.assertEqual(store.rows[0]["outcome"], "unverified")

    def test_setup_screen_after_tap_refuses(self):
        result, _d, _s = _place(
            "Priya", driver=_FakeDriver(call_state="setup"))
        self.assertFalse(result["ok"])
        self.assertIn("pair your phone", result["message"])


class TestLogging(_GuardIsolatedTestCase):
    def test_log_entry_follows_calls_page_shape(self):
        result, _driver, store = _place("Mum")
        self.assertEqual(len(store.rows), 1)
        row = store.rows[0]
        self.assertEqual(row["direction"], "out")
        self.assertEqual(row["number"], "447000111111")
        # No voice agent involved: agent_id is None, and the
        # transcript says plainly that this was Phone Link.
        self.assertIsNone(row["agent_id"])
        self.assertEqual(row["outcome"], "phone-link")
        # Phase 19 item 4: the call is recorded as owner-spoken
        # disclosure — the owner identified VYUK as AI before dialling.
        self.assertEqual(row["disclosure"], "owner-spoken")
        self.assertEqual(row["transcript"][0]["kind"], "phone-link")
        self.assertIn("Phone Link", row["transcript"][0]["detail"])
        self.assertEqual(result["call_record"], row)

    def test_log_phone_link_call_direct(self):
        store = _FakeStore()
        row = phone_link.log_phone_link_call(
            "919876543210", "Priya", 1234.0, "phone-link", store=store)
        self.assertEqual(row["number"], "919876543210")
        self.assertEqual(row["started"], 1234.0)

    def test_logging_failure_does_not_break_call(self):
        class _BrokenStore:
            def record_call(self, *args, **kwargs):
                raise RuntimeError("disk full")

            def close(self):
                pass

        result, _d, _s = _place("Priya", store=_BrokenStore())
        self.assertTrue(result["ok"])
        self.assertIsNone(result["call_record"])


class TestEndCall(_GuardIsolatedTestCase):
    def test_end_call_verified(self):
        driver = _FakeDriver(call_state="in_call",
                             initial_state="in_call")
        result = phone_link.end_phone_link_call(driver=driver)
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])
        self.assertTrue(driver.end_tapped)
        self.assertIn("Call ended", result["message"])

    def test_end_call_unreadable_state_is_honest(self):
        driver = _FakeDriver(call_state="in_call",
                             initial_state="in_call")
        driver._state_after_end = "unknown"
        result = phone_link.end_phone_link_call(driver=driver)
        self.assertTrue(result["ok"])
        self.assertFalse(result["verified"])
        self.assertIn("can't confirm", result["message"])

    def test_end_call_failure(self):
        class _NoEnd(_FakeDriver):
            def end_call(self):
                return False, "no End call control found"

        result = phone_link.end_phone_link_call(
            driver=_NoEnd(call_state="in_call",
                          initial_state="in_call"))
        self.assertFalse(result["ok"])
        self.assertIn("couldn't end", result["message"].lower())


class TestStatus(_GuardIsolatedTestCase):
    def test_status_read(self):
        status = phone_link.read_phone_link_status(
            driver=_FakeDriver(call_state="idle"))
        self.assertTrue(status["app_present"])
        self.assertTrue(status["phone_paired"])
        self.assertEqual(status["call_state"], "idle")

    def test_real_driver_on_linux_refuses_honestly(self):
        # The default driver on this (Linux) machine: Phone Link
        # is a Windows app, so app_present is a hard fail, not
        # an exception and not a pretend pass.
        driver = phone_link.WindowsPhoneLinkDriver()
        present, _detail = driver.app_present()
        self.assertIs(present, False)
        launched, _reason = driver.launch()
        self.assertIs(launched, False)


class TestStoreUpdate(unittest.TestCase):
    """Phase 14 (14c, D-A50): update_call_end on the real store
    — the SQL, not the fake."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = VoiceAgentStore(
            path=os.path.join(self.tmp.name, "calls.db"))

    def tearDown(self):
        self.store.close()

    def _record(self, outcome="phone-link"):
        return self.store.record_call(
            "out", "447000111111", None, 1000.0, None, outcome,
            [{"step": 0, "kind": "phone-link",
              "detail": "Call through Microsoft Phone Link"}])

    def test_stamp_sets_ended_and_keeps_the_rest(self):
        row = self._record()
        stamped = self.store.update_call_end(row["id"], 1252.0)
        self.assertEqual(stamped["ended"], 1252.0)
        self.assertEqual(stamped["started"], 1000.0)
        self.assertEqual(stamped["number"], "447000111111")
        self.assertEqual(stamped["outcome"], "phone-link")
        back = self.store.get_call(row["id"])
        self.assertEqual(back["ended"], 1252.0)
        self.assertEqual(len(back["transcript"]), 1)

    def test_outcome_and_note_are_optional(self):
        row = self._record()
        stamped = self.store.update_call_end(
            row["id"], 1100.0, outcome="phone-link-ended",
            note="Call ended through VYUK.")
        self.assertEqual(stamped["outcome"], "phone-link-ended")
        back = self.store.get_call(row["id"])
        self.assertEqual(len(back["transcript"]), 2)
        self.assertEqual(back["transcript"][0]["detail"],
                         "Call through Microsoft Phone Link")
        self.assertEqual(back["transcript"][1]["kind"], "ended")
        self.assertIn("ended through VYUK",
                      back["transcript"][1]["detail"])

    def test_missing_id_refuses(self):
        self.assertIsNone(self.store.update_call_end(999, 1100.0))

    def test_already_ended_refuses_a_second_stamp(self):
        row = self._record()
        self.assertIsNotNone(self.store.update_call_end(row["id"], 1100.0))
        self.assertIsNone(self.store.update_call_end(row["id"], 1200.0))
        back = self.store.get_call(row["id"])
        self.assertEqual(back["ended"], 1100.0)

    def test_latest_open_phone_link_call(self):
        self.assertIsNone(self.store.latest_open_phone_link_call())
        first = self._record()
        second = self._record()
        self.assertEqual(
            self.store.latest_open_phone_link_call()["id"],
            second["id"])
        self.store.update_call_end(second["id"], 1100.0)
        self.assertEqual(
            self.store.latest_open_phone_link_call()["id"],
            first["id"])
        # SIP rows and unverified placements are never the handle.
        self.store.record_call("in", "919876543210", 1, 2000.0, None,
                               "answered", [])
        self.store.record_call("out", "919876543210", None, 2000.0,
                               None, "unverified", [])
        self.assertEqual(
            self.store.latest_open_phone_link_call()["id"],
            first["id"])


class TestActiveCall(_GuardIsolatedTestCase):
    """Phase 14 (14c, D-A51): one call at a time."""

    def test_second_call_while_active_refuses_before_confirm(self):
        asked = []
        driver = _FakeDriver(call_state="in_call",
                             initial_state="in_call")
        result, driver, store = _place(
            "Priya", driver=driver,
            confirm=lambda: asked.append(1) or True)
        self.assertFalse(result["ok"])
        self.assertIn("already on a call", result["message"])
        self.assertEqual(asked, [])
        self.assertEqual(driver.called, [])
        self.assertEqual(store.rows, [])

    def test_dialing_and_ringing_count_as_active(self):
        for state in ("dialing", "ringing"):
            result, _d, _s = _place(
                "Priya", driver=_FakeDriver(
                    call_state="in_call", initial_state=state))
            self.assertFalse(result["ok"], state)
            self.assertIn("already on a call", result["message"])

    def test_unknown_state_does_not_block_a_place(self):
        result, driver, _store = _place(
            "Priya", driver=_FakeDriver(
                call_state="in_call", initial_state="unknown"))
        self.assertTrue(result["ok"])
        self.assertEqual(driver.called, [("919876543210", "Priya")])


class TestEndCallStamps(_GuardIsolatedTestCase):
    """Phase 14 (14c): "End the call" stamps the record it placed."""

    def test_end_stamps_ended_and_names_the_duration(self):
        result, driver, store = _place("Priya")
        self.assertTrue(result["ok"])
        # 4 minutes 12 seconds of talk, backdated on the row.
        store.rows[0]["started"] -= 252.0
        driver._initial_state = "in_call"
        ended = phone_link.end_phone_link_call(driver=driver, store=store)
        self.assertTrue(ended["ok"])
        self.assertTrue(ended["verified"])
        self.assertIn("4 minutes 12 seconds", ended["message"])
        self.assertAlmostEqual(ended["duration_seconds"], 252.0, delta=2.0)
        self.assertEqual(len(store.rows), 1)
        row = store.rows[0]
        self.assertIsNotNone(row["ended"])
        self.assertEqual(row["outcome"], "phone-link")
        self.assertEqual(ended["call_record"]["id"], row["id"])
        self.assertEqual(row["transcript"][-1]["kind"], "ended")

    def test_end_with_no_active_call_refuses(self):
        driver = _FakeDriver(call_state="in_call",
                             initial_state="idle")
        result = phone_link.end_phone_link_call(driver=driver)
        self.assertFalse(result["ok"])
        self.assertIn("No active call", result["message"])
        self.assertFalse(driver.end_tapped)

    def test_end_without_a_record_still_ends_honestly(self):
        driver = _FakeDriver(call_state="in_call",
                             initial_state="in_call")
        result = phone_link.end_phone_link_call(
            driver=driver, store=_FakeStore())
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])
        self.assertIn("could not be stamped", result["message"])
        self.assertIsNone(result["call_record"])


class TestStatusStampsObservedEnd(_GuardIsolatedTestCase):
    """Phase 14 (14c, D14-2/D-A8): a call ended on the phone
    itself is stamped on the next status read — observed time,
    no polling loop."""

    def test_status_read_stamps_an_open_record_when_idle(self):
        result, driver, store = _place("Priya")
        self.assertTrue(result["ok"])
        # The phone ends the call: the driver now reads idle.
        driver._call_state = "idle"
        status = phone_link.read_phone_link_status(
            driver=driver, store=store)
        self.assertEqual(status["call_state"], "idle")
        row = store.rows[0]
        self.assertIsNotNone(row["ended"])
        self.assertEqual(row["outcome"], "phone-link")
        self.assertIn("observed idle",
                      row["transcript"][-1]["detail"])

    def test_second_status_read_does_not_restamp(self):
        result, driver, store = _place("Priya")
        driver._call_state = "idle"
        phone_link.read_phone_link_status(driver=driver, store=store)
        first_ended = store.rows[0]["ended"]
        phone_link.read_phone_link_status(driver=driver, store=store)
        self.assertEqual(store.rows[0]["ended"], first_ended)
        # 4 steps: placement, the Phase 19 item 4 disclosure
        # step, the outcome stamp, the ended stamp.
        self.assertEqual(len(store.rows[0]["transcript"]), 4)

    def test_unverified_placement_is_never_stamped(self):
        result, _driver, store = _place(
            "Priya", driver=_FakeDriver(call_state="unknown"))
        self.assertFalse(result["verified"])
        self.assertEqual(store.rows[0]["outcome"], "unverified")
        driver = _FakeDriver(call_state="idle", initial_state="idle")
        phone_link.read_phone_link_status(driver=driver, store=store)
        self.assertIsNone(store.rows[0]["ended"])


class TestCallPlacedUndo(_GuardIsolatedTestCase):
    """Phase 14 (14c, D-A52): a verified placement records
    "call placed" for undo; anything else records nothing."""

    def setUp(self):
        # Guard isolation first: place calls the abuse guard
        # (Phase 19 item 5, 3 calls/hour/recipient), and this file
        # places several calls to "Priya" — a shared counters file
        # would refuse the 4th call.
        super().setUp()
        from core import undo_completion as _undo7
        from core.resilience import resilience_gate as _gate
        self._undo_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._undo_tmp.cleanup)
        _gate.reset_for_tests()
        _gate.configure_undo(os.path.join(self._undo_tmp.name, "undo.json"))
        _undo7.ensure_undo_completion_registered()
        self._gate = _gate

    def tearDown(self):
        self._gate.reset_for_tests()
        super().tearDown()

    def _entries(self):
        return self._gate.shared_undo_store()._load()

    def test_verified_place_records_call_placed(self):
        result, _driver, _store = _place("Priya")
        self.assertTrue(result["ok"])
        entries = self._entries()
        self.assertEqual(len(entries), 1, entries)
        entry = entries[0]
        self.assertEqual(entry["class"], "call placed")
        self.assertFalse(entry["undoable"])
        self.assertEqual(entry["after"]["to"], "919876543210")
        self.assertEqual(entry["after"]["name"], "Priya")

    def test_unverified_place_records_nothing(self):
        result, _driver, _store = _place(
            "Priya", driver=_FakeDriver(call_state="unknown"))
        self.assertFalse(result["verified"])
        self.assertEqual(self._entries(), [])

    def test_refused_place_records_nothing(self):
        result, _driver, _store = _place(
            "Priya", confirm=lambda: False)
        self.assertFalse(result["ok"])
        self.assertEqual(self._entries(), [])

    def test_place_without_a_store_configured_still_places(self):
        self._gate.reset_for_tests()
        result, _driver, _store = _place("Priya")
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])


if __name__ == "__main__":
    unittest.main()
