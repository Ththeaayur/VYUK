import datetime
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import profiles
from core.voice_pin import check_voice_pin, set_voice_pin


class ProfilesDeep3Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name) / "data"
        self.base.mkdir()
        profiles.note_process_start()
        owner_dir = profiles.profile_dir(self.base, profiles.OWNER_SLUG)
        owner_dir.mkdir(parents=True)
        set_voice_pin(str(owner_dir), "1111")
        registry = {"profiles": {profiles.OWNER_SLUG: {
            "slug": profiles.OWNER_SLUG, "name": "Owner",
            "manifest": {"can_send": True, "can_call": True,
                         "can_spend": True, "google": "own",
                         "folders": []},
            "shares": [], "failed_attempts": 0, "locked_until": "",
            "last_switched_at": ""}}}
        profiles._save_registry(self.base, registry)
        profiles._set_active(self.base, profiles.OWNER_SLUG)

    def tearDown(self):
        profiles.note_process_start()
        self._tmp.cleanup()

    def enrol(self, **kw):
        args = {"name": "Priya", "pin": "2222", "pin_confirm": "2222",
                "owner_pin": "1111", "google": "none"}
        args.update(kw)
        return profiles.create_profile(self.base, **args)

    def enrol_and_switch(self, **kw):
        result = self.enrol(**kw)
        self.assertTrue(result["ok"], result)
        switched = profiles.switch_profile(self.base, "guest", "2222")
        self.assertTrue(switched["ok"], switched)
        return result


class TestAncestorShares(ProfilesDeep3Base):
    def test_share_ancestor_of_data_refuses(self):
        self.enrol()
        result = profiles.grant_share(
            self.base, str(self.base.parent), owner_pin="1111")
        self.assertFalse(result["ok"], result)

    def test_enrol_folder_ancestor_of_data_refuses(self):
        result = self.enrol(folders=[str(self.base.parent)])
        self.assertFalse(result["ok"], result)
        self.assertNotIn(
            "guest", profiles._load_registry(self.base)["profiles"])

    def test_stored_ancestor_share_cannot_reach_loose_owner_files(self):
        self.enrol_and_switch()
        registry = profiles._load_registry(self.base)
        registry["profiles"]["guest"]["shares"] = [
            {"kind": "folder", "path": str(self.base.parent),
             "access": "read"}]
        profiles._save_registry(self.base, registry)
        (self.base / "notes.txt").write_text("owner", encoding="utf-8")
        (self.base / ".env").write_text("KEY=x", encoding="utf-8")
        self.assertFalse(profiles.check_cross_boundary(
            self.base, str(self.base / "notes.txt"))["allowed"])
        self.assertFalse(profiles.check_cross_boundary(
            self.base, str(self.base / ".env"))["allowed"])
        self.assertFalse(profiles.is_shared_path(
            self.base, str(self.base / ".env"), "guest"))
        self.assertFalse(profiles.is_shared_path(
            self.base, str(self.base / "assistant.db"), "guest"))


class TestSwitchRequestParsing(ProfilesDeep3Base):
    def test_punctuated_instruction_is_an_instruction(self):
        for text in ("switch to Priya, send mum a message",
                     "switch to Priya; send mum",
                     "switch to Priya. Send mum",
                     "switch to Priya please send mum",
                     "switch to Priya then"):
            target, has_instruction = profiles.parse_switch_request(text)
            self.assertEqual(target, "priya", text)
            self.assertTrue(has_instruction, text)

    def test_negated_switch_is_never_a_switch(self):
        for text in ("don't switch to Priya", "do not switch to Priya",
                     "never switch to Priya"):
            target, has_instruction = profiles.parse_switch_request(text)
            self.assertIsNone(target, text)
            self.assertTrue(has_instruction, text)

    def test_plain_and_unicode_switch_still_parse(self):
        self.assertEqual(
            profiles.parse_switch_request("please switch to Priya"),
            ("priya", False))
        self.assertEqual(
            profiles.parse_switch_request("switch to Priya please"),
            ("priya", False))
        target, has_instruction = profiles.parse_switch_request(
            "switch to José and send mum")
        self.assertEqual(target, "josé")
        self.assertTrue(has_instruction)


class TestBrowserProfileShapes(ProfilesDeep3Base):
    def test_guest_only_opens_own_chrome_profile(self):
        for requested in ("Default", "Default.", "Profile 1",
                          "Profile 3", "Default Profile", 123, None, ""):
            self.assertIsNotNone(profiles.refuse_owner_browser_as(
                self.base, "guest", requested), requested)
        self.assertIsNone(profiles.refuse_owner_browser_as(
            self.base, "guest", "Profile 2"))

    def test_recovered_opens_no_chrome_profile(self):
        self.assertIsNotNone(profiles.refuse_owner_browser_as(
            self.base, "recovered", "Profile 2"))
        self.assertIsNone(
            profiles.browser_profile_for(self.base, "recovered"))
        self.assertIsNone(profiles.browser_profile_for(self.base, None))
        self.assertIsNone(profiles.browser_profile_for(self.base, 123))

    def test_owner_slug_shapes_resolve_to_owner(self):
        for slug in ("owner", " Owner ", "OWNER"):
            self.assertEqual(
                profiles.browser_profile_for(self.base, slug), "Default")
            self.assertIsNone(profiles.refuse_owner_browser_as(
                self.base, slug, "Default"))


class TestActorAndActionShapes(ProfilesDeep3Base):
    def test_actor_shapes_normalise(self):
        self.enrol_and_switch(can_send=True)
        for actor in ("guest", " guest ", "GUEST"):
            self.assertTrue(profiles.check_action_allowed(
                self.base, "send", actor=actor)["allowed"], actor)
        for actor in ("owner", " Owner ", "OWNER"):
            self.assertTrue(profiles.check_action_allowed(
                self.base, "send", actor=actor)["allowed"], actor)
        for actor in (123, "recovered", "nobody", ""):
            self.assertFalse(profiles.check_action_allowed(
                self.base, "send", actor=actor)["allowed"], actor)

    def test_reauth_action_shapes_normalise(self):
        self.enrol_and_switch(can_send=True)
        profiles.note_process_start()
        for action in ("send", "Send", "SEND", " send "):
            self.assertTrue(profiles.needs_reauth_for_consequential(
                self.base, action), action)
        self.assertFalse(profiles.needs_reauth_for_consequential(
            self.base, 123))


class TestPinPaths(ProfilesDeep3Base):
    def test_invalid_pin_shape_spends_no_budget(self):
        self.enrol()
        for pin in ("", "abcd", "12", "123456789"):
            result = profiles.switch_profile(self.base, "guest", pin)
            self.assertFalse(result["ok"], pin)
            self.assertIn("4 to 8 digits", result["reason"])
        self.assertTrue(
            profiles.switch_profile(self.base, "guest", "2222")["ok"])

    def test_check_voice_pin_invalid_shape_spends_no_budget(self):
        guest_dir = profiles.profile_dir(self.base, "guest")
        guest_dir.mkdir(parents=True)
        set_voice_pin(str(guest_dir), "2222")
        for pin in ("", "abcd", "12"):
            self.assertFalse(check_voice_pin(str(guest_dir), pin))
        self.assertTrue(check_voice_pin(str(guest_dir), "2222"))

    def test_switch_to_profile_with_no_pin_names_it(self):
        self.enrol_and_switch()
        set_voice_pin(
            str(profiles.profile_dir(self.base, "owner")), "")
        for _ in range(3):
            result = profiles.switch_profile(self.base, "owner", "1111")
            self.assertFalse(result["ok"])
            self.assertIn("no PIN is set", result["reason"])
        registry = profiles._load_registry(self.base)
        self.assertEqual(
            registry["profiles"]["owner"].get("failed_attempts", 0), 0)

    def test_switch_now_shapes_and_aware_lock(self):
        self.enrol()
        registry = profiles._load_registry(self.base)
        local_now = datetime.datetime.now().astimezone()
        locked = (local_now + datetime.timedelta(minutes=5)).astimezone(
            datetime.timezone(datetime.timedelta(hours=-5)))
        registry["profiles"]["guest"]["locked_until"] = locked.isoformat()
        profiles._save_registry(self.base, registry)
        result = profiles.switch_profile(
            self.base, "guest", "2222", now=local_now)
        self.assertFalse(result["ok"], result)
        self.assertIn("locked", result["reason"])
        registry = profiles._load_registry(self.base)
        registry["profiles"]["guest"]["locked_until"] = ""
        profiles._save_registry(self.base, registry)
        self.assertTrue(profiles.switch_profile(
            self.base, "guest", "2222", now="not a time")["ok"])


class TestSummaryAndFolderShapes(ProfilesDeep3Base):
    def test_summary_folder_newline_flattened(self):
        summary = profiles.enrolment_summary(
            "Priya", folders=["/tmp/x\nPriya can send messages: yes"],
            can_send=False, can_call=False, can_spend=False,
            google="none")
        self.assertNotIn("\n", summary)
        self.assertIn("send messages: no", summary)

    def test_enrol_folder_file_refuses_and_duplicates_collapse(self):
        a_file = self.base / "afile"
        a_file.write_text("x", encoding="utf-8")
        self.assertFalse(self.enrol(folders=[str(a_file)])["ok"])
        folder = str(self.base / "priya")
        result = self.enrol(folders=[folder, folder])
        self.assertTrue(result["ok"], result)
        manifest = profiles._load_registry(
            self.base)["profiles"]["guest"]["manifest"]
        self.assertEqual(manifest["folders"], [folder])

    def test_bidi_name_stripped_and_resolves(self):
        result = self.enrol(name="Priya\u202eSharma")
        self.assertTrue(result["ok"], result)
        self.assertNotIn("\u202e", result["summary"])
        self.assertEqual(
            profiles.resolve_slug(self.base, "PriyaSharma"), "guest")

    def test_possessive_and_owner_alias_resolve(self):
        self.enrol()
        self.assertEqual(
            profiles.resolve_slug(self.base, "Priya's"), "guest")
        self.assertEqual(
            profiles.resolve_slug(self.base, "the owner"), "owner")
        self.assertTrue(
            profiles.guard_person_read(self.base, "myself")["allowed"])


class TestShareAndRemovalShapes(ProfilesDeep3Base):
    def test_revoke_empty_refuses_and_cwd_share_stands(self):
        self.enrol()
        folder = str(self.base / "shared")
        self.assertTrue(profiles.grant_share(
            self.base, folder, owner_pin="1111")["ok"])
        result = profiles.revoke_share(
            self.base, "", owner_pin="1111")
        self.assertFalse(result["ok"])
        self.assertEqual(
            profiles.shared_paths_for(self.base, "guest"), [folder])

    def test_share_existing_file_refuses(self):
        self.enrol()
        a_file = self.base / "afile"
        a_file.write_text("x", encoding="utf-8")
        self.assertFalse(profiles.grant_share(
            self.base, str(a_file), owner_pin="1111")["ok"])

    def test_shared_paths_slug_shapes(self):
        self.enrol()
        folder = str(self.base / "shared")
        profiles.grant_share(self.base, folder, owner_pin="1111")
        self.assertEqual(
            profiles.shared_paths_for(self.base, " Guest "), [folder])
        self.assertEqual(profiles.shared_paths_for(self.base, "owner"), [])
        self.assertEqual(
            profiles.shared_paths_for(self.base, "recovered"), [])
        self.assertEqual(profiles.shared_paths_for(self.base, 123), [])

    def test_remove_file_shaped_guest_dir_deletes(self):
        self.enrol()
        guest_dir = profiles.profile_dir(self.base, "guest")
        shutil.rmtree(guest_dir)
        guest_dir.write_text("x", encoding="utf-8")
        result = profiles.remove_profile(
            self.base, "guest", owner_pin="1111", delete_data=True)
        self.assertTrue(result["ok"], result)
        self.assertFalse(os.path.exists(guest_dir))

    def test_audit_filter_case_and_cap(self):
        self.enrol_and_switch()
        events = profiles.list_audit_events(self.base, profile="GUEST")
        self.assertTrue(events)
        self.assertTrue(all(
            e["acting_profile"] == "guest" for e in events))


if __name__ == "__main__":
    unittest.main()
