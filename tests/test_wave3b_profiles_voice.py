"""Wave 3b wiring fix (W-30–W-34) — the second person, voice-path proofs.

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly, no injectable is
passed at the funnel boundary. The only fakes are the seams the
production code already owns (the calendar service fetch, the
same way test_phase15_voice fakes the transcribe engine) — the
voice path itself is real, including the confirm gate: a gated
tool with no approval runs nothing, and a PIN is never echoed
in any result.
"""

import datetime
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

import core.config as config
import core.confirm_gate as confirm_gate
from core import disk_index as di
from core import google_services_calendar as gcal
from core import injection
from core import profiles
from core.funnel import rule_of_two
from core import tool_receipts
from core.funnel.tool_classification import classify_call
from core.funnel.tools_gate import _confirmation_args, _needs_confirmation
from core.funnel.tools_registry import tools
from core.memory import memory_files
from core.voice_pin import set_voice_pin


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result")


def _make_photo(path, exif_date=None):
    img = Image.new("RGB", (8, 8), color="red")
    if exif_date:
        exif = Image.Exif()
        exif[36867] = exif_date  # DateTimeOriginal
        img.save(path, exif=exif)
    else:
        img.save(path)


class ProfilesVoiceBase(unittest.TestCase):
    """Tmp data dir, owner PIN 1111, no second person yet."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        # File-content results taint the session (the egress rule
        # then gates reads outside _LOCAL_ONLY_READS); every test
        # starts untainted, the _journey_base.py isolation shape.
        # The Rule-of-Two session budget is process-global too —
        # taint + a calendar read + a state change would trip it
        # for every later call — so it resets per test as well
        # (rule_of_two.reset_for_tests, the test seam).
        injection.clear_taint(force=True)
        rule_of_two.reset_for_tests()
        self._orig_data_dir = config.DATA_DIR
        config.DATA_DIR = self.data_dir
        self._orig_di_data_dir = di.DATA_DIR
        di.DATA_DIR = self.data_dir
        tool_receipts.reset_default()
        profiles.note_process_start()
        owner_dir = profiles.profile_dir(self.data_dir, profiles.OWNER_SLUG)
        owner_dir.mkdir(parents=True, exist_ok=True)
        set_voice_pin(str(owner_dir), "1111")
        registry = profiles._load_registry(self.data_dir)
        registry.setdefault("profiles", {})[profiles.OWNER_SLUG] = {
            "slug": profiles.OWNER_SLUG, "name": "Owner",
            "created_at": "2026-12-05T00:00:00",
            "manifest": {"can_send": True, "can_call": True,
                         "can_spend": True, "google": "own",
                         "folders": []},
            "shares": [], "failed_attempts": 0, "locked_until": "",
            "last_switched_at": ""}
        profiles._save_registry(self.data_dir, registry)
        profiles._set_active(self.data_dir, profiles.OWNER_SLUG)

    def tearDown(self):
        di.set_data_dir(None)
        profiles.note_process_start()
        injection.clear_taint(force=True)
        rule_of_two.reset_for_tests()
        config.DATA_DIR = self._orig_data_dir
        di.DATA_DIR = self._orig_di_data_dir
        tool_receipts.reset_default()
        self._tmp.cleanup()

    def _enrol_args(self, **overrides):
        args = {"name": "Priya", "owner_pin": "1111", "pin": "2222",
                "pin_confirm": "2222"}
        args.update(overrides)
        return args

    def _enrol_priya(self, **overrides):
        speech = _result(_call("add_second_person",
                               self._enrol_args(**overrides),
                               approve=True))
        self.assertIn("Added Priya", speech)
        return speech

    def _switch(self, person, pin, **kwargs):
        args = {"person": person, "pin": pin}
        args.update(kwargs)
        return _result(_call("switch_profile", args, approve=True))


class TestVoiceEnrol(ProfilesVoiceBase):
    """W-30 — 'Add Priya as a second person'."""

    def test_voice_enrols_priya_and_summarises_limits(self):
        self.assertTrue(_needs_confirmation(
            "add_second_person", self._enrol_args()))
        speech = self._enrol_priya()
        # The limits summary is spoken aloud, before/while the
        # profile is created (D3).
        self.assertIn("can't see the owner's", speech)
        self.assertIn("can send messages: no", speech)
        self.assertIn("can make calls: no", speech)
        self.assertIn("can spend money: no", speech)
        self.assertIn("Chrome", speech)
        registry = profiles._load_registry(self.data_dir)
        self.assertIn("guest", registry["profiles"])
        self.assertEqual(registry["profiles"]["guest"]["name"], "Priya")

    def test_voice_enrol_runs_nothing_without_approval(self):
        payload = _call("add_second_person", self._enrol_args())
        self.assertEqual(payload.get("kind"), "not_confirmed")
        registry = profiles._load_registry(self.data_dir)
        self.assertNotIn("guest", registry["profiles"])

    def test_voice_enrol_refuses_wrong_owner_pin(self):
        speech = _result(_call(
            "add_second_person",
            self._enrol_args(owner_pin="9999"), approve=True))
        self.assertIn("couldn't add", speech.lower())
        self.assertIn("owner", speech.lower())
        # No PIN is ever echoed in the refusal.
        self.assertNotIn("9999", speech)
        self.assertNotIn("1111", speech)
        registry = profiles._load_registry(self.data_dir)
        self.assertNotIn("guest", registry["profiles"])

    def test_voice_enrol_refuses_mismatched_pins(self):
        speech = _result(_call(
            "add_second_person",
            self._enrol_args(pin_confirm="3333"), approve=True))
        self.assertIn("did not match", speech)
        self.assertNotIn("3333", speech)


class TestVoiceSeparation(ProfilesVoiceBase):
    """W-31 — cross-profile reads are refused in production."""

    def _fake_calendar(self):
        today = datetime.date.today().isoformat()
        event = {"summary": "Dentist with Priya",
                 "start": {"date": today}, "end": {"date": today}}
        service = mock.patch.object(
            gcal, "_service_or_failure",
            return_value=(object(), None))
        fetch = mock.patch.object(
            gcal, "_fetch_events_paged",
            return_value=([event], {"complete": True,
                                    "scope_note": False,
                                    "partial": ""}))
        return service, fetch

    def test_owner_cannot_read_priyas_calendar(self):
        self._enrol_priya()
        speech = _result(_call(
            "get_upcoming_events", {"for_person": "Priya"},
            approve=True))
        self.assertIn("Priya's data", speech)
        self.assertIn("can't read it", speech)
        speech = _result(_call(
            "get_todays_schedule", {"for_person": "Priya"},
            approve=True))
        self.assertIn("Priya's data", speech)

    def test_priya_reads_her_own_calendar(self):
        self._enrol_priya()
        self._switch("Priya", "2222")
        service, fetch = self._fake_calendar()
        service.start()
        fetch.start()
        try:
            speech = _result(_call(
                "get_upcoming_events", {"for_person": "Priya"},
                approve=True))
            self.assertIn("Dentist with Priya", speech)
            # And the bare "show me my calendar" — no for_person.
            speech = _result(_call("get_upcoming_events", {},
                                   approve=True))
            self.assertIn("Dentist with Priya", speech)
        finally:
            fetch.stop()
            service.stop()

    def test_guest_cannot_search_owner_folder(self):
        self._enrol_priya()
        self._switch("Priya", "2222")
        owner_root = str(profiles.profile_dir(
            self.data_dir, profiles.OWNER_SLUG))
        result = _result(_call(
            "search_file_contents",
            {"query": "invoice", "folder": owner_root},
            approve=True))
        self.assertIn("the owner's data", result)
        self.assertIn("can't read it as guest", result)
        # The owner's loose files at the base data dir (before
        # migration) are refused by the allowlist branch, not
        # the profile-root branch.
        (self.data_dir / "loose.txt").write_text("invoice total 9\n")
        result = _result(_call(
            "search_file_contents",
            {"query": "invoice", "folder": str(self.data_dir)},
            approve=True))
        self.assertIn("outside what the owner allowed", result)
        self.assertIn("Priya", result)

    def test_guest_can_search_shared_folder(self):
        shared = Path(self._tmp.name) / "shared"
        shared.mkdir()
        (shared / "note.txt").write_text(
            "the harbour lighthouse invoice total is 42\n")
        self._enrol_priya()
        _result(_call("share_with_second_person",
                      {"folder": str(shared), "owner_pin": "1111"},
                      approve=True))
        self._switch("Priya", "2222")
        result = _result(_call(
            "search_file_contents",
            {"query": "lighthouse", "folder": str(shared)}))
        self.assertIn("lighthouse", result)

    def test_ask_about_file_cross_profile_refused(self):
        self._enrol_priya()
        speech = _result(_call(
            "ask_about_file",
            {"question": "find Priya's invoice",
             "for_person": "Priya"}))
        self.assertIn("Priya's data", speech)


class TestVoiceSwitch(ProfilesVoiceBase):
    """W-32 — switch discipline: wrong PIN, lock, no switch-then-instruct."""

    def test_wrong_pin_refused_and_active_stays_owner(self):
        self._enrol_priya()
        speech = self._switch("Priya", "9999")
        self.assertIn("couldn't switch", speech)
        self.assertIn("that PIN is not right", speech)
        self.assertNotIn("9999", speech)
        self.assertEqual(profiles.active_profile(self.data_dir), "owner")

    def test_three_wrong_pins_lock_switching(self):
        self._enrol_priya()
        speech = self._switch("Priya", "9999")
        self.assertIn("not right", speech)
        speech = self._switch("Priya", "9999")
        self.assertIn("not right", speech)
        speech = self._switch("Priya", "9999")
        self.assertIn("locked", speech)
        # Even the right PIN does not unlock it.
        speech = self._switch("Priya", "2222")
        self.assertIn("locked", speech)
        self.assertEqual(profiles.active_profile(self.data_dir), "owner")

    def test_switch_then_instruct_is_refused(self):
        self._enrol_priya()
        speech = self._switch("Priya", "2222",
                              also="send mum a message")
        self.assertIn("Switch first, then ask", speech)
        self.assertEqual(profiles.active_profile(self.data_dir), "owner")
        # The whole phrase in the person field is refused too.
        speech = _result(_call(
            "switch_profile",
            {"person": "switch to Priya and send mum a message",
             "pin": "2222"}, approve=True))
        self.assertIn("Switch first, then ask", speech)
        self.assertEqual(profiles.active_profile(self.data_dir), "owner")

    def test_switch_success_greets_with_limits(self):
        self._enrol_priya()
        speech = self._switch("Priya", "2222")
        self.assertIn("Priya", speech)
        self.assertIn("can't see the owner's", speech)
        self.assertEqual(profiles.active_profile(self.data_dir), "guest")
        self.assertIn("Priya", _result(_call("who_is_listening", {})))

    def test_guest_send_reasks_for_pin_after_restart(self):
        # Priya may send (manifest allows it) — but only while
        # the switch was made in this run. After a restart the
        # same send re-asks for the PIN (R15-5).
        self._enrol_priya(can_send=True)
        self._switch("Priya", "2222")
        payload = _call("social_send",
                        {"action": "prepare", "recipient": "Mum",
                         "text": "hi"}, approve=True)
        result = _result(payload)
        self.assertIsInstance(result, dict)
        # In-run: the profile gate passes — the call gets past
        # it (it fails later, on the unknown recipient, not on
        # the profile).
        self.assertNotIn("PIN", str(result.get("reason") or ""))
        profiles.note_process_start()  # a fresh process
        payload = _call("social_send",
                        {"action": "prepare", "recipient": "Mum",
                         "text": "hi"}, approve=True)
        result = _result(payload)
        self.assertFalse(result.get("ok"))
        self.assertIn("PIN", result.get("reason") or "")


class TestVoiceSharing(ProfilesVoiceBase):
    """W-33 — share, find, revoke, search stops finding."""

    def setUp(self):
        super().setUp()
        self.photos_dir = Path(self._tmp.name) / "photos"
        self.photos_dir.mkdir()
        self._orig_memories_env = os.environ.get("VYUK_MEMORIES_DIR")
        self.memories_dir = Path(self._tmp.name) / "memories"
        self.memories_dir.mkdir()
        os.environ["VYUK_MEMORIES_DIR"] = str(self.memories_dir)
        _make_photo(self.photos_dir / "IMG_2041.jpg",
                    "2025:03:12 19:04:00")
        _make_photo(self.photos_dir / "birthday_cake.jpg",
                    "2025:03:14 12:00:00")
        (self.photos_dir / "note.txt").write_text(
            "the harbour lighthouse invoice total is 42\n")

    def tearDown(self):
        if self._orig_memories_env is None:
            os.environ.pop("VYUK_MEMORIES_DIR", None)
        else:
            os.environ["VYUK_MEMORIES_DIR"] = self._orig_memories_env
        super().tearDown()

    def test_share_grant_revoke_round_trip(self):
        self._enrol_priya()
        self.assertTrue(_needs_confirmation(
            "share_with_second_person",
            {"folder": str(self.photos_dir), "owner_pin": "1111"}))
        speech = _result(_call(
            "share_with_second_person",
            {"folder": str(self.photos_dir), "owner_pin": "1111"},
            approve=True))
        self.assertIn("Shared", speech)
        self.assertIn("Priya", speech)
        listed = _result(_call("list_shared_with_second_person", {},
                               approve=True))
        self.assertIn(str(self.photos_dir), listed)
        # As Priya, the shared file is findable in search — and
        # the shared PHOTO is findable by the birthday question
        # (the grant indexed the folder into her photo index).
        self._switch("Priya", "2222")
        memory_files.write_fact(
            {"category": "people", "key": "Dad", "kind": "person",
             "value": "Dad — father\nLoves cricket"})
        memory_files.write_fact(
            {"category": "people", "key": "Dad birthday",
             "value": "Dad's birthday is 12 March"})
        answer = _result(_call(
            "ask_about_file",
            {"question": "find the photo from dad's birthday"},
            approve=True))
        self.assertIn("IMG_2041.jpg", answer)
        found = _result(_call(
            "search_indexed_files", {"query": "lighthouse"},
            approve=True))
        self.assertIn("note.txt", found)
        # Back to the owner, revoke — search stops finding it.
        self._switch("Owner", "1111")
        speech = _result(_call(
            "stop_sharing_with_second_person",
            {"folder": str(self.photos_dir), "owner_pin": "1111"},
            approve=True))
        self.assertIn("Stopped sharing", speech)
        self.assertIn("gone from their search", speech)
        listed = _result(_call("list_shared_with_second_person", {},
                               approve=True))
        self.assertIn("Nothing is shared", listed)
        self._switch("Priya", "2222")
        found = _result(_call(
            "search_indexed_files", {"query": "lighthouse"},
            approve=True))
        self.assertNotIn("note.txt", found)
        # The photo is gone from her search too — the revoke
        # dropped the photo rows, not just the file rows.
        answer = _result(_call(
            "ask_about_file",
            {"question": "find the photo from dad's birthday"},
            approve=True))
        self.assertNotIn("IMG_2041.jpg", answer)

    def test_share_needs_owner_pin(self):
        self._enrol_priya()
        speech = _result(_call(
            "share_with_second_person",
            {"folder": str(self.photos_dir), "owner_pin": "9999"},
            approve=True))
        self.assertIn("couldn't share", speech.lower())
        self.assertNotIn("9999", speech)


class TestVoiceRemoval(ProfilesVoiceBase):
    """W-34 — removal kills the PIN; the audit shows it."""

    def test_remove_kills_pin_and_audit_shows_it(self):
        self._enrol_priya()
        self.assertTrue(_needs_confirmation(
            "remove_second_person",
            {"person": "Priya", "owner_pin": "1111"}))
        speech = _result(_call(
            "remove_second_person",
            {"person": "Priya", "owner_pin": "1111"}, approve=True))
        self.assertIn("PIN stops working immediately", speech)
        # The PIN no longer switches anything.
        refused = self._switch("Priya", "2222")
        self.assertIn("no profile", refused)
        # The audit shows the removal.
        audit = _result(_call("list_profile_audit", {}))
        self.assertIn("profile_removed", audit)
        self.assertIn("Priya", audit)

    def test_remove_needs_owner_pin(self):
        self._enrol_priya()
        speech = _result(_call(
            "remove_second_person",
            {"person": "Priya", "owner_pin": "9999"}, approve=True))
        self.assertIn("couldn't remove", speech.lower())
        registry = profiles._load_registry(self.data_dir)
        self.assertIn("guest", registry["profiles"])

    def test_remove_refuses_when_registry_write_fails(self):
        # Merge-resolution fix: remove_profile used to call
        # _save_registry without checking its bool, so a failed
        # write still claimed the removal. The claim now rests
        # on the atomic write reporting success (A3-atomic).
        self._enrol_priya()
        with mock.patch.object(profiles, "_save_registry",
                               return_value=False):
            speech = _result(_call(
                "remove_second_person",
                {"person": "Priya", "owner_pin": "1111"},
                approve=True))
        self.assertIn("couldn't remove", speech.lower())
        registry = profiles._load_registry(self.data_dir)
        self.assertIn("guest", registry["profiles"])

    def test_guest_audit_sees_only_own_events(self):
        self._enrol_priya()
        self._switch("Priya", "2222")
        audit = _result(_call("list_profile_audit", {}))
        self.assertIn("profile_switched", audit)
        # The enrolment (an owner event) is not theirs to read.
        self.assertNotIn("profile_created", audit)


if __name__ == "__main__":
    unittest.main()
