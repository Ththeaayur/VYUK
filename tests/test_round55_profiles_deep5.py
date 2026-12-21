import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from core import profiles
from core.voice_pin import (
    check_voice_pin,
    pin_lock_seconds_remaining,
    redact_voice_pin_phrase,
    set_owner_voice_pin,
    set_voice_pin,
)


class ProfilesDeep5(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name) / "data"
        self.base.mkdir()
        set_voice_pin(str(self.base), "1234")

    def tearDown(self):
        self.tmp.cleanup()

    def enrol(self, **kw):
        args = dict(name="Priya", pin="5678", pin_confirm="5678",
                    owner_pin="1234")
        args.update(kw)
        result = profiles.create_profile(self.base, **args)
        self.assertTrue(result["ok"], result)
        return result

    def test_guest_root_file_never_falls_back_to_owner_base(self):
        self.enrol()
        profiles._set_active(self.base, "guest")
        shutil.rmtree(self.base / "profiles" / "guest")
        (self.base / "profiles" / "guest").write_text(
            "x", encoding="utf-8")
        self.assertEqual(
            profiles.effective_data_dir(self.base),
            self.base / "profiles" / "guest")

    def test_recovered_root_file_never_falls_back_to_owner_base(self):
        self.enrol()
        profiles._set_active(self.base, "guest")
        (self.base / "profiles" / "recovered").write_text(
            "x", encoding="utf-8")
        profiles._registry_path(self.base).write_text(
            "{bad", encoding="utf-8")
        self.assertEqual(profiles.active_profile(self.base), "recovered")
        self.assertEqual(
            profiles.effective_data_dir(self.base),
            self.base / "profiles" / "recovered")

    def test_stored_case_variant_and_third_slugs_are_inert(self):
        self.enrol()
        for slug in ("Owner", "mallory", "recovered"):
            registry = profiles._load_registry(self.base)
            registry["profiles"][slug] = {
                "name": "Mallory",
                "manifest": {"can_send": True, "can_call": True,
                             "can_spend": True, "google": "own",
                             "folders": []},
                "shares": []}
            profiles._save_registry(self.base, registry)
            profiles._set_active(self.base, slug)
            profiles.note_switch_in_run(slug)
            self.assertEqual(
                profiles.active_profile(self.base), "recovered", slug)
            self.assertFalse(profiles.check_action_allowed(
                self.base, "send")["allowed"], slug)
            self.assertFalse(
                profiles.google_allowed(self.base)["allowed"], slug)
            self.assertEqual(
                profiles.effective_data_dir(self.base),
                self.base / "profiles" / "recovered", slug)
            registry = profiles._load_registry(self.base)
            self.assertNotIn(slug, registry["profiles"])

    def test_registry_and_active_symlinks_not_followed(self):
        self.enrol()
        outside = Path(self.tmp.name) / "outside.json"
        outside.write_text(json.dumps({"profiles": {
            "guest": {"name": "Priya",
                      "manifest": {"can_send": True, "folders": []},
                      "shares": []}}}), encoding="utf-8")
        registry_path = profiles._registry_path(self.base)
        registry_path.unlink()
        os.symlink(outside, registry_path)
        self.assertTrue(profiles._registry_corrupt(self.base))
        self.assertEqual(profiles._load_registry(self.base)["profiles"], {})

    def test_owner_pin_dir_symlink_to_guest_refused(self):
        self.enrol()
        os.symlink(self.base / "profiles" / "guest",
                   self.base / "profiles" / "owner")
        self.assertEqual(profiles.owner_pin_dir(self.base), self.base)
        photos = Path(self.tmp.name) / "photos"
        photos.mkdir()
        result = profiles.grant_share(
            self.base, str(photos), owner_pin="5678")
        self.assertFalse(result["ok"])
        set_owner_voice_pin(str(self.base), "")
        self.assertTrue(check_voice_pin(
            str(self.base / "profiles" / "guest"), "5678"))

    def test_pin_file_symlink_to_guest_refused(self):
        self.enrol()
        (self.base / "voice_pin.bin").unlink()
        os.symlink(self.base / "profiles" / "guest" / "voice_pin.bin",
                   self.base / "voice_pin.bin")
        self.assertFalse(check_voice_pin(str(self.base), "5678"))
        photos = Path(self.tmp.name) / "photos"
        photos.mkdir()
        self.assertFalse(profiles.grant_share(
            self.base, str(photos), owner_pin="5678")["ok"])

    def test_switch_guest_dir_symlink_refused(self):
        self.enrol()
        shutil.rmtree(self.base / "profiles" / "guest")
        os.symlink(self.base, self.base / "profiles" / "guest")
        result = profiles.switch_profile(self.base, "guest", "1234")
        self.assertFalse(result["ok"])
        self.assertEqual(profiles.active_profile(self.base), "owner")

    def test_attempts_duplicate_huge_and_junk_now(self):
        self.enrol()
        guest = str(self.base / "profiles" / "guest")
        attempts = Path(guest) / "voice_pin_attempts.json"
        attempts.write_text(
            '{"failed":3,"failed":0,"locked_until":9999999999,'
            '"locked_until":0}', encoding="utf-8")
        self.assertGreater(pin_lock_seconds_remaining(guest), 0)
        attempts.write_text(
            '{"failed":3,"locked_until":1' + "0" * 400 + "}",
            encoding="utf-8")
        self.assertGreater(pin_lock_seconds_remaining(guest), 0)
        self.assertEqual(
            pin_lock_seconds_remaining(guest, now_epoch=float("nan")),
            600)
        self.assertFalse(check_voice_pin(
            guest, "5678", now_epoch=float("inf")))
        self.assertFalse(check_voice_pin(guest, "5678", now_epoch="soon"))

    def test_migration_symlink_targets_refused_before_copy(self):
        self.enrol()
        (self.base / "loose.txt").write_text(
            "owner secret", encoding="utf-8")
        os.symlink(self.base / "profiles" / "guest",
                   self.base / "profiles" / "owner")
        result = profiles.perform_migration(self.base, confirm=True)
        self.assertFalse(result["ok"])
        self.assertFalse(result["moved"])
        self.assertFalse(
            (self.base / "profiles" / "guest" / "loose.txt").exists())
        self.assertTrue((self.base / "loose.txt").exists())

    def test_migration_backup_symlink_and_corrupt_registry(self):
        self.enrol()
        (self.base / "loose.txt").write_text("x", encoding="utf-8")
        shared = Path(self.tmp.name) / "shared"
        shared.mkdir()
        os.symlink(shared, self.base / "backup-before-profiles")
        result = profiles.perform_migration(self.base, confirm=True)
        self.assertFalse(result["moved"])
        self.assertEqual(list(shared.iterdir()), [])
        (self.base / "backup-before-profiles").unlink()
        profiles._registry_path(self.base).write_text(
            "{bad", encoding="utf-8")
        result = profiles.perform_migration(self.base, confirm=True)
        self.assertFalse(result["moved"])
        self.assertTrue((self.base / "loose.txt").exists())
        self.assertFalse(profiles.migration_plan(
            Path(self.tmp.name) / "missing")["needed"])

    def test_pin_redact_spoken_variants(self):
        for text in ("voice pin is 1234", "my pin is 1234",
                     "voice-pin 1234", "voice pin: 1234",
                     "voice pin = 1234", "unlock voice is 1234",
                     "pin 1234"):
            self.assertNotIn("1234", redact_voice_pin_phrase(text), text)
        self.assertEqual(
            redact_voice_pin_phrase("call mum at 2468"),
            "call mum at 2468")
        self.assertEqual(
            redact_voice_pin_phrase("shipping 1234 boxes"),
            "shipping 1234 boxes")

    def test_hidden_and_surrogate_name_text_cleaned(self):
        self.enrol(name="Pri\ud800\u2060ya")
        registry = profiles._load_registry(self.base)
        self.assertEqual(
            registry["profiles"]["guest"]["name"], "Priya")
        self.assertEqual(
            profiles.resolve_slug(self.base, "Pri\u2060ya"), "guest")
        self.assertNotIn("\ud800", profiles.who_is_listening(self.base))

    def test_share_cap_and_nested_revoke(self):
        self.enrol()
        for index in range(20):
            folder = Path(self.tmp.name) / ("f%d" % index)
            folder.mkdir()
            self.assertTrue(profiles.grant_share(
                self.base, str(folder), owner_pin="1234")["ok"])
        extra = Path(self.tmp.name) / "extra"
        extra.mkdir()
        self.assertFalse(profiles.grant_share(
            self.base, str(extra), owner_pin="1234")["ok"])
        self.assertEqual(
            len(profiles.shared_paths_for(self.base, "guest")), 20)

    def test_revoke_parent_drops_child_and_child_names_parent(self):
        self.enrol()
        photos = Path(self.tmp.name) / "photos"
        (photos / "private").mkdir(parents=True)
        profiles.grant_share(self.base, str(photos), owner_pin="1234")
        profiles.grant_share(
            self.base, str(photos / "private"), owner_pin="1234")
        child = profiles.revoke_share(
            self.base, str(photos / "private"), owner_pin="1234")
        self.assertFalse(child["ok"])
        self.assertTrue(profiles.is_shared_path(
            self.base, str(photos / "private" / "x.jpg"), "guest"))
        parent = profiles.revoke_share(
            self.base, str(photos), owner_pin="1234")
        self.assertTrue(parent["ok"])
        self.assertEqual(parent["revoked_shares"], 2)
        self.assertFalse(profiles.is_shared_path(
            self.base, str(photos / "private" / "x.jpg"), "guest"))

    def test_archive_symlink_refuses_before_removal(self):
        self.enrol()
        shared = Path(self.tmp.name) / "shared"
        shared.mkdir()
        profiles.grant_share(self.base, str(shared), owner_pin="1234")
        os.symlink(shared, self.base / "profiles" / "_archived")
        result = profiles.remove_profile(
            self.base, "guest", owner_pin="1234", delete_data=False)
        self.assertFalse(result["ok"])
        self.assertEqual(list(shared.iterdir()), [])
        self.assertIn(
            "guest", profiles._load_registry(self.base)["profiles"])

    def test_remove_guest_symlink_names_target_left(self):
        self.enrol()
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "keep.txt").write_text("keep", encoding="utf-8")
        shutil.rmtree(self.base / "profiles" / "guest")
        os.symlink(outside, self.base / "profiles" / "guest")
        result = profiles.remove_profile(
            self.base, "guest", owner_pin="1234", delete_data=True)
        self.assertTrue(result["ok"], result)
        self.assertIn("target was left in place", result["disposition"])
        self.assertTrue((outside / "keep.txt").exists())


if __name__ == "__main__":
    unittest.main()
