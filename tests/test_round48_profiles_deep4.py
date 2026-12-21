import datetime
import json
import os
import tempfile
import unittest
from pathlib import Path

from core import profiles
from core.voice_pin import redact_voice_pin_phrase, set_voice_pin


class ProfilesDeep4(unittest.TestCase):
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

    def test_backup_folder_cannot_be_shared_or_enrolled(self):
        self.enrol()
        backup = self.base / "backup-before-profiles"
        backup.mkdir()
        (backup / "assistant.db").write_text("owner", encoding="utf-8")
        result = profiles.grant_share(
            self.base, str(backup), owner_pin="1234")
        self.assertFalse(result["ok"])
        self.assertFalse(profiles.is_shared_path(
            self.base, str(backup / "assistant.db"), "guest"))
        verdict = profiles.check_cross_boundary(
            self.base, str(backup / "assistant.db"), actor="guest")
        self.assertFalse(verdict["allowed"])

    def test_loose_store_folder_cannot_be_enrolled(self):
        memories = self.base / "memories"
        memories.mkdir()
        result = profiles.create_profile(
            self.base, name="Priya", pin="5678", pin_confirm="5678",
            owner_pin="1234", folders=[str(memories)])
        self.assertFalse(result["ok"])

    def test_stored_share_inside_base_is_inert(self):
        self.enrol()
        backup = self.base / "backup-before-profiles"
        backup.mkdir()
        registry = profiles._load_registry(self.base)
        registry["profiles"]["guest"]["shares"] = [
            {"kind": "folder", "path": str(backup), "access": "read"}]
        profiles._save_registry(self.base, registry)
        self.assertFalse(profiles.is_shared_path(
            self.base, str(backup / "assistant.db"), "guest"))

    def test_registry_tmp_symlink_not_followed(self):
        self.enrol()
        victim = self.base / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        tmp = profiles._registry_path(self.base).with_suffix(".tmp")
        os.symlink(victim, tmp)
        self.assertTrue(profiles._save_registry(
            self.base, profiles._load_registry(self.base)))
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")
        self.assertFalse(profiles._registry_path(self.base).is_symlink())

    def test_active_tmp_symlink_not_followed(self):
        self.enrol()
        victim = self.base / "victim.txt"
        victim.write_text("keep", encoding="utf-8")
        tmp = profiles._active_path(self.base).with_suffix(".tmp")
        os.symlink(victim, tmp)
        self.assertTrue(profiles._set_active(self.base, "guest"))
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")
        self.assertFalse(profiles._active_path(self.base).is_symlink())
        self.assertEqual(profiles.active_profile(self.base), "guest")

    def test_duplicate_registry_keys_do_not_grant(self):
        self.enrol()
        path = profiles._registry_path(self.base)
        data = json.loads(path.read_text(encoding="utf-8"))
        text = json.dumps(data)[:-1] + (
            ',"profiles":{"guest":{"name":"Priya","manifest":'
            '{"can_send":true,"folders":[]},"shares":[]}}}')
        path.write_text(text, encoding="utf-8")
        self.assertTrue(profiles._registry_corrupt(self.base))
        self.assertEqual(profiles._load_registry(self.base)["profiles"], {})
        self.assertEqual(profiles.active_profile(self.base), "owner")

    def test_duplicate_active_keys_fail_closed(self):
        self.enrol()
        profiles._active_path(self.base).write_text(
            '{"active":"guest","active":"owner"}', encoding="utf-8")
        self.assertEqual(profiles.active_profile(self.base), "recovered")

    def test_duplicate_audit_keys_skipped_and_future_not_first(self):
        self.enrol()
        with open(profiles._audit_path(self.base), "a",
                  encoding="utf-8") as handle:
            handle.write(
                '{"ts":"2026-01-01","kind":"a","kind":"b",'
                '"acting_profile":"guest","detail":"dup"}\n')
            handle.write(json.dumps({
                "ts": "9999-01-01", "kind": "forged",
                "acting_profile": "guest", "detail": "future"}) + "\n")
        events = profiles.list_audit_events(self.base)
        self.assertFalse(any(e.get("detail") == "dup" for e in events))
        self.assertNotEqual(events[0].get("detail"), "future")

    def test_action_and_actor_shapes_normalise(self):
        self.enrol()
        registry = profiles._load_registry(self.base)
        registry["profiles"]["guest"]["manifest"]["can_send"] = True
        profiles._save_registry(self.base, registry)
        profiles.note_switch_in_run("guest")
        self.assertTrue(profiles.check_action_allowed(
            self.base, " Send ", actor="guest")["allowed"])
        verdict = profiles.check_cross_boundary(
            self.base, str(Path(self.tmp.name)), actor=" Guest ")
        self.assertIn("outside", verdict["reason"])

    def test_switch_to_the_owner_alias(self):
        self.enrol()
        result = profiles.switch_profile(self.base, "the owner", "1234")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["profile"], "owner")

    def test_reserved_spoken_names_refused(self):
        for name in ("The Owner", "Me", "Myself", "My Own"):
            result = profiles.create_profile(
                self.base, name=name, pin="5678", pin_confirm="5678",
                owner_pin="1234")
            self.assertFalse(result["ok"], name)

    def test_reauth_junk_now_refuses_not_crashes(self):
        self.enrol()
        registry = profiles._load_registry(self.base)
        registry["profiles"]["guest"]["last_switched_at"] = (
            datetime.datetime.now().isoformat())
        profiles._save_registry(self.base, registry)
        profiles._set_active(self.base, "guest")
        self.assertTrue(profiles.needs_reauth_for_consequential(
            self.base, "send", timeout_s=60, now="tomorrow"))

    def test_share_access_upgrade_and_revoke_drop_shape(self):
        self.enrol()
        folder = Path(self.tmp.name) / "photos"
        folder.mkdir()
        self.assertTrue(profiles.grant_share(
            self.base, str(folder), owner_pin="1234",
            access="read")["ok"])
        upgraded = profiles.grant_share(
            self.base, str(folder), owner_pin="1234",
            access="read+write")
        self.assertTrue(upgraded["ok"], upgraded)
        self.assertEqual(upgraded["share"]["access"], "read+write")
        revoked = profiles.revoke_share(
            self.base, str(folder), owner_pin="1234",
            drop_index_rows_fn=lambda slug, path: "false")
        self.assertTrue(revoked["ok"])
        self.assertIs(revoked["index_rows_dropped"], False)

    def test_unicode_name_resolves_and_switches(self):
        self.enrol(name="Café")
        self.assertEqual(
            profiles.resolve_slug(self.base, "Cafe\u0301"), "guest")
        self.assertEqual(
            profiles.resolve_slug(self.base, "Caf\u200bé"), "guest")
        result = profiles.switch_profile(self.base, "Cafe\u0301", "5678")
        self.assertTrue(result["ok"], result)

    def test_switch_possessive_profile_parse(self):
        target, instruction = profiles.parse_switch_request(
            "switch to Priya's profile")
        self.assertEqual(target, "priya")
        self.assertFalse(instruction)
        self.enrol()
        self.assertEqual(
            profiles.resolve_slug(self.base, "Priya's profile"), "guest")

    def test_migration_symlink_only_not_needed(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "x.txt").write_text("hi", encoding="utf-8")
        os.symlink(outside, self.base / "linkdir")
        (self.base / "voice_pin.bin").unlink()
        plan = profiles.migration_plan(self.base)
        self.assertFalse(plan["needed"])
        done = profiles.perform_migration(self.base, confirm=True)
        self.assertFalse(done["moved"])

    def test_guest_dir_symlink_refused_at_create(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (self.base / "profiles").mkdir()
        os.symlink(outside, self.base / "profiles" / "guest")
        result = profiles.create_profile(
            self.base, name="Priya", pin="5678", pin_confirm="5678",
            owner_pin="1234")
        self.assertFalse(result["ok"])
        self.assertEqual(list(outside.iterdir()), [])

    def test_pin_redact_long_digit_runs(self):
        self.assertEqual(
            redact_voice_pin_phrase("voice pin 123456789 ok"),
            "voice pin **** ok")
        self.assertEqual(
            redact_voice_pin_phrase("voice pin 1 2 3 4 5 6 7 8 9"),
            "voice pin ****")

    def test_guest_index_folder_refuses_profile_data(self):
        self.enrol()
        report = profiles._guest_index_folder(
            self.base, str(self.base / "backup-before-profiles"))
        self.assertIn("not indexed", report)


if __name__ == "__main__":
    unittest.main()
