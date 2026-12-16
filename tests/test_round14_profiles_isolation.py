import datetime
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import config, profiles  # noqa: E402
from core.voice_pin import set_voice_pin  # noqa: E402


class ProfilesIsolationBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self._saved_data_dir = config.DATA_DIR
        config.DATA_DIR = self.base
        profiles.note_process_start()
        set_voice_pin(str(self.base), "1111")
        registry = profiles._load_registry(self.base)
        registry["profiles"][profiles.OWNER_SLUG] = {
            "slug": profiles.OWNER_SLUG, "name": "Owner",
            "manifest": {"can_send": True, "can_call": True,
                         "can_spend": True, "google": "own",
                         "folders": []},
            "shares": [], "failed_attempts": 0, "locked_until": "",
            "last_switched_at": ""}
        profiles._save_registry(self.base, registry)
        profiles._set_active(self.base, profiles.OWNER_SLUG)
        result = profiles.create_profile(
            self.base, name="Priya", pin="2222", pin_confirm="2222",
            owner_pin="1111")
        self.assertTrue(result["ok"], result)
        self.guest_root = profiles.profile_dir(
            self.base, profiles.GUEST_SLUG)

    def tearDown(self):
        from core import disk_index
        disk_index.set_data_dir(None)
        config.DATA_DIR = self._saved_data_dir
        profiles.note_process_start()
        self._tmp.cleanup()

    def switch(self, slug, pin):
        result = profiles.switch_profile(self.base, slug, pin)
        self.assertTrue(result["ok"], result)
        profiles.apply_active_profile(self.base)
        profiles.note_switch_in_run(slug)
        return result


class TestPrivateStorePaths(ProfilesIsolationBase):
    def test_named_stores_resolve_under_guest_root(self):
        (self.base / "permission_grants.json").write_text(
            '{"owner": true}', encoding="utf-8")
        self.switch(profiles.GUEST_SLUG, "2222")
        from core import (always_allow, confirm_gate_allowlist,
                          morning_briefing, permission_grants, scheduler,
                          social_people_graph)
        from core.memory import knowledge, playbook_store
        from core import skills_productivity
        paths = [
            permission_grants._grants_path(),
            permission_grants._folders_path(),
            always_allow._events_path(),
            confirm_gate_allowlist._allowlist_path(),
            confirm_gate_allowlist._paused_path(),
            scheduler._default_store_path(),
            Path(social_people_graph.default_graph_path()),
            Path(knowledge.knowledge_db_path()),
            morning_briefing._data_dir(),
            skills_productivity._store_path(),
            playbook_store.default_playbook_path(),
        ]
        for path in paths:
            self.assertTrue(
                str(path).startswith(str(self.guest_root)), path)
        self.assertFalse(
            (self.guest_root / "permission_grants.json").exists())

    def test_owner_still_adopts_legacy_tree_file(self):
        legacy = (Path(__file__).resolve().parent.parent / "data"
                  / "round14_legacy_probe.json")
        self.addCleanup(lambda: legacy.unlink(missing_ok=True))
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_text('{"owner": true}', encoding="utf-8")
        target = profiles.profile_store_path(
            "round14_legacy_probe.json", legacy)
        self.assertEqual(target, self.base / "round14_legacy_probe.json")
        self.assertTrue(target.exists())
        self.switch(profiles.GUEST_SLUG, "2222")
        guest_target = profiles.profile_store_path(
            "round14_legacy_probe.json", legacy)
        self.assertEqual(
            guest_target,
            self.guest_root / "round14_legacy_probe.json")
        self.assertFalse(guest_target.exists())

    def test_shared_and_private_stores_are_named(self):
        self.assertIn("permission_grants.json",
                      profiles.PRIVATE_STORE_FILES)
        self.assertIn("people_graph.json", profiles.PRIVATE_STORE_FILES)
        self.assertTrue(any("settings" in item
                            for item in profiles.SHARED_STORES))
        self.assertTrue(any("audit" in item
                            for item in profiles.SHARED_STORES))


class TestSwitchMidSession(ProfilesIsolationBase):
    def test_memory_store_follows_switch(self):
        from core.memory.memory import MemoryStore
        store = MemoryStore()
        self.assertTrue(store.save_fact(
            "profile", "favourite_colour", "owner-only-value"))
        self.switch(profiles.GUEST_SLUG, "2222")
        self.assertNotIn("owner-only-value",
                         store.get_memory_context_prompt())
        self.assertTrue(store.save_fact(
            "profile", "favourite_food", "guest-only-value"))
        self.switch(profiles.OWNER_SLUG, "1111")
        prompt = store.get_memory_context_prompt()
        self.assertIn("owner-only-value", prompt)
        self.assertNotIn("guest-only-value", prompt)

    def test_scheduler_reminders_follow_switch(self):
        from core.scheduler import ProactiveScheduler
        sched = ProactiveScheduler()
        when = datetime.datetime.now(datetime.timezone.utc) \
            + datetime.timedelta(hours=2)
        sched.add_reminder("owner-reminder", when, "owner message")
        self.switch(profiles.GUEST_SLUG, "2222")
        self.assertEqual(sched.get_all_reminders(), [])
        sched.add_reminder("guest-reminder", when, "guest message")
        labels = [r["label"] for r in sched.get_all_reminders()]
        self.assertEqual(labels, ["guest-reminder"])
        self.assertTrue(
            (self.guest_root / "scheduler_reminders.json").exists())
        self.switch(profiles.OWNER_SLUG, "1111")
        labels = [r["label"] for r in sched.get_all_reminders()]
        self.assertEqual(labels, ["owner-reminder"])

    def test_constant_stores_repoint_on_switch(self):
        from core.brain import planner_storage, routine_scheduler
        saved = (planner_storage._DATA_DIR, planner_storage._PLANS_PATH,
                 planner_storage._ROUTINES_PATH,
                 routine_scheduler._DATA_DIR,
                 routine_scheduler._STATE_PATH)
        try:
            self.switch(profiles.GUEST_SLUG, "2222")
            self.assertEqual(planner_storage._ROUTINES_PATH,
                             self.guest_root / "routines.json")
            self.assertEqual(routine_scheduler._STATE_PATH,
                             self.guest_root / "routine_state.json")
            self.switch(profiles.OWNER_SLUG, "1111")
            self.assertEqual(planner_storage._ROUTINES_PATH,
                             self.base / "routines.json")
        finally:
            (planner_storage._DATA_DIR, planner_storage._PLANS_PATH,
             planner_storage._ROUTINES_PATH,
             routine_scheduler._DATA_DIR,
             routine_scheduler._STATE_PATH) = saved


class TestExportIsolation(ProfilesIsolationBase):
    def test_guest_export_holds_guest_not_owner(self):
        from core import backup
        (self.base / "memories").mkdir(exist_ok=True)
        (self.base / "memories" / "owner.md").write_text(
            "owner-export-secret", encoding="utf-8")
        (self.guest_root / "memories").mkdir(parents=True, exist_ok=True)
        (self.guest_root / "memories" / "guest.md").write_text(
            "guest-export-note", encoding="utf-8")
        backup.set_backup_passphrase(str(self.guest_root), "guest-pass")
        self.switch(profiles.GUEST_SLUG, "2222")
        bundle = self.base / "guest.vyukbak"
        backup.export_my_data(str(bundle))
        target = self.base / "restored"
        target.mkdir()
        backup.restore_bundle(
            str(bundle), str(target), passphrase="guest-pass")
        restored = "\n".join(
            p.read_text(encoding="utf-8", errors="replace")
            for p in target.rglob("*") if p.is_file())
        self.assertIn("guest-export-note", restored)
        self.assertNotIn("owner-export-secret", restored)


class TestCorruptRegistry(ProfilesIsolationBase):
    def test_corrupt_registry_fails_closed(self):
        self.switch(profiles.GUEST_SLUG, "2222")
        (self.base / "profiles" / "profiles.json").write_text(
            "{corrupt", encoding="utf-8")
        self.assertEqual(profiles.active_profile(self.base),
                         profiles.RECOVERED_SLUG)
        self.assertEqual(
            profiles.effective_data_dir(self.base),
            profiles.profile_dir(self.base, profiles.RECOVERED_SLUG))
        result = profiles.create_profile(
            self.base, name="New", pin="3333", pin_confirm="3333",
            owner_pin="1111")
        self.assertFalse(result["ok"])
        self.assertIn("damaged", result["reason"])

    def test_recorded_guest_without_registry_fails_closed(self):
        profiles._set_active(self.base, profiles.GUEST_SLUG)
        (self.base / "profiles" / "profiles.json").unlink()
        self.assertEqual(profiles.active_profile(self.base),
                         profiles.RECOVERED_SLUG)
        self.assertEqual(
            profiles.effective_data_dir(self.base),
            profiles.profile_dir(self.base, profiles.RECOVERED_SLUG))

    def test_create_refuses_unregistered_guest_data(self):
        result = profiles.remove_profile(
            self.base, profiles.GUEST_SLUG, owner_pin="1111",
            delete_data=False)
        self.assertTrue(result["ok"], result)
        self.guest_root.mkdir(parents=True, exist_ok=True)
        (self.guest_root / "leftover.txt").write_text(
            "previous person", encoding="utf-8")
        result = profiles.create_profile(
            self.base, name="New", pin="3333", pin_confirm="3333",
            owner_pin="1111")
        self.assertFalse(result["ok"])
        self.assertIn("previous second person", result["reason"])


class TestRemoval(ProfilesIsolationBase):
    def test_remove_active_guest_kills_pin_and_data(self):
        (self.guest_root / "private.txt").write_text(
            "guest data", encoding="utf-8")
        self.switch(profiles.GUEST_SLUG, "2222")
        result = profiles.remove_profile(
            self.base, profiles.GUEST_SLUG, owner_pin="1111")
        self.assertTrue(result["ok"], result)
        self.assertFalse(self.guest_root.exists())
        self.assertEqual(profiles.active_profile(self.base),
                         profiles.OWNER_SLUG)
        again = profiles.switch_profile(
            self.base, profiles.GUEST_SLUG, "2222")
        self.assertFalse(again["ok"])

    def test_registry_save_failure_removes_nothing(self):
        (self.guest_root / "private.txt").write_text(
            "guest data", encoding="utf-8")
        with mock.patch.object(profiles, "_save_registry",
                               return_value=False):
            result = profiles.remove_profile(
                self.base, profiles.GUEST_SLUG, owner_pin="1111")
        self.assertFalse(result["ok"])
        self.assertTrue((self.guest_root / "private.txt").exists())
        registry = profiles._load_registry(self.base)
        self.assertIn(profiles.GUEST_SLUG, registry["profiles"])


if __name__ == "__main__":
    unittest.main()
