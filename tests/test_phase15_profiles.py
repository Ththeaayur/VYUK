"""Phase 15 (15.5) — a second person: separation-model tests.

Every test here is local and headless. The PINs are stored via
the secrets store (protected, per profile dir), never in plain
text, never echoed in any assertion message.
"""

import datetime
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import profiles  # noqa: E402
from core.voice_pin import set_voice_pin  # noqa: E402


def _owner_with_pin(base):
    profiles.note_process_start()
    owner_dir = profiles.profile_dir(base, profiles.OWNER_SLUG)
    owner_dir.mkdir(parents=True, exist_ok=True)
    set_voice_pin(str(owner_dir), "1111")
    registry = profiles._load_registry(base)
    registry.setdefault("profiles", {})[profiles.OWNER_SLUG] = {
        "slug": profiles.OWNER_SLUG, "name": "Owner",
        "created_at": "2026-12-05T00:00:00",
        "manifest": {"can_send": True, "can_call": True,
                     "can_spend": True, "google": "own", "folders": []},
        "shares": [], "failed_attempts": 0, "locked_until": "",
        "last_switched_at": ""}
    profiles._save_registry(base, registry)
    profiles._set_active(base, profiles.OWNER_SLUG)


class ProfilesTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        profiles.note_process_start()
        _owner_with_pin(self.base)

    def tearDown(self):
        profiles.note_process_start()
        self._tmp.cleanup()

    def _enrol(self, name="Priya", pin="2222", **kw):
        args = {"name": name, "pin": pin, "pin_confirm": pin,
                "owner_pin": "1111", "folders": [str(self.base / "priya")],
                "google": "none"}
        args.update(kw)
        return profiles.create_profile(self.base, **args)


class TestEnrolment(ProfilesTestBase):
    def test_create_needs_owner_pin(self):
        result = profiles.create_profile(
            self.base, name="Priya", pin="2222", pin_confirm="2222",
            owner_pin="9999")
        self.assertFalse(result["ok"])
        self.assertIn("owner", result["reason"].lower())

    def test_create_needs_pin_twice_matching(self):
        result = profiles.create_profile(
            self.base, name="Priya", pin="2222", pin_confirm="3333",
            owner_pin="1111")
        self.assertFalse(result["ok"])
        self.assertIn("did not match", result["reason"])

    def test_create_defaults_are_no_send_no_call_no_spend_local(self):
        result = self._enrol()
        self.assertTrue(result["ok"], result)
        registry = profiles._load_registry(self.base)
        manifest = registry["profiles"]["guest"]["manifest"]
        self.assertFalse(manifest["can_send"])
        self.assertFalse(manifest["can_call"])
        self.assertFalse(manifest["can_spend"])
        self.assertEqual(manifest["google"], "none")

    def test_create_requires_different_pin_from_owner(self):
        result = self._enrol(pin="1111")
        self.assertFalse(result["ok"])

    def test_second_profile_is_the_limit(self):
        self.assertTrue(self._enrol()["ok"])
        result = self._enrol(name="Ravi", pin="3333")
        self.assertFalse(result["ok"])
        self.assertIn("two", result["reason"])

    def test_enrolment_summary_states_limits_and_chrome_boundary(self):
        summary = profiles.enrolment_summary(
            "Priya", folders=["/x"], can_send=False, can_call=False,
            can_spend=False, google="none")
        self.assertIn("can't see the owner's", summary)
        self.assertIn("Chrome", summary)
        self.assertIn("PIN", summary)


class TestSwitching(ProfilesTestBase):
    def test_switch_needs_correct_pin(self):
        self.assertTrue(self._enrol()["ok"])
        result = profiles.switch_profile(self.base, "guest", "9999")
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "that PIN is not right")
        self.assertEqual(profiles.active_profile(self.base), "owner")

    def test_switch_success_greets_with_limits(self):
        self.assertTrue(self._enrol()["ok"])
        result = profiles.switch_profile(self.base, "guest", "2222")
        self.assertTrue(result["ok"], result)
        self.assertEqual(profiles.active_profile(self.base), "guest")
        self.assertIn("Priya", result["greeting"])
        self.assertIn("can't see the owner's", result["greeting"])

    def test_switch_by_name_works(self):
        self.assertTrue(self._enrol()["ok"])
        result = profiles.switch_profile(self.base, "priya", "2222")
        self.assertTrue(result["ok"], result)

    def test_three_wrong_pins_lock_switching_for_ten_minutes(self):
        self.assertTrue(self._enrol()["ok"])
        now = datetime.datetime(2026, 12, 5, 12, 0, 0)
        for _ in range(3):
            result = profiles.switch_profile(self.base, "guest", "9999",
                                             now=now)
            self.assertFalse(result["ok"])
        self.assertIn("locked", result["reason"])
        # Even the right PIN does not unlock it.
        locked = profiles.switch_profile(self.base, "guest", "2222",
                                         now=now)
        self.assertFalse(locked["ok"])
        self.assertIn("locked", locked["reason"])
        # After the lock window, the right PIN works.
        later = now + datetime.timedelta(minutes=11)
        unlocked = profiles.switch_profile(self.base, "guest", "2222",
                                           now=later)
        self.assertTrue(unlocked["ok"], unlocked)

    def test_switch_back_to_owner_needs_owner_pin(self):
        self.assertTrue(self._enrol()["ok"])
        self.assertTrue(profiles.switch_profile(self.base, "guest", "2222")["ok"])
        result = profiles.switch_profile(self.base, "owner", "2222")
        self.assertFalse(result["ok"])
        back = profiles.switch_profile(self.base, "owner", "1111")
        self.assertTrue(back["ok"], back)

    def test_switch_then_instruct_is_refused(self):
        target, has_instruction = profiles.parse_switch_request(
            "switch to Priya and send mum a message")
        self.assertEqual(target, "priya")
        self.assertTrue(has_instruction)
        plain, plain_instruction = profiles.parse_switch_request(
            "switch to Priya")
        self.assertEqual(plain, "priya")
        self.assertFalse(plain_instruction)

    def test_who_is_listening_names_the_profile(self):
        self.assertTrue(self._enrol()["ok"])
        profiles.switch_profile(self.base, "guest", "2222")
        self.assertIn("Priya", profiles.who_is_listening(self.base))

    def test_switch_is_audited(self):
        self.assertTrue(self._enrol()["ok"])
        profiles.switch_profile(self.base, "guest", "2222")
        events = profiles.list_audit_events(self.base, profile="guest")
        self.assertTrue(any(e["kind"] == "profile_switched" for e in events))


class TestConsequentialReauth(ProfilesTestBase):
    def test_non_owner_reasks_after_restart_per_session_default(self):
        self.assertTrue(self._enrol()["ok"])
        profiles.switch_profile(self.base, "guest", "2222")
        self.assertFalse(profiles.needs_reauth_for_consequential(
            self.base, "send"))
        profiles.note_process_start()  # a fresh process: new session
        self.assertTrue(profiles.needs_reauth_for_consequential(
            self.base, "send"))

    def test_owner_never_reasks(self):
        self.assertFalse(profiles.needs_reauth_for_consequential(
            self.base, "send"))
        self.assertFalse(profiles.needs_reauth_for_consequential(
            self.base, "purchase"))

    def test_timeout_option_reasks_after_timeout(self):
        self.assertTrue(self._enrol()["ok"])
        now = datetime.datetime(2026, 12, 5, 12, 0, 0)
        profiles.switch_profile(self.base, "guest", "2222", now=now)
        self.assertFalse(profiles.needs_reauth_for_consequential(
            self.base, "send", timeout_s=60,
            now=now + datetime.timedelta(seconds=30)))
        self.assertTrue(profiles.needs_reauth_for_consequential(
            self.base, "send", timeout_s=60,
            now=now + datetime.timedelta(seconds=61)))


class TestBoundaries(ProfilesTestBase):
    def test_cross_boundary_read_is_refused_and_names_the_boundary(self):
        self.assertTrue(self._enrol()["ok"])
        profiles.switch_profile(self.base, "guest", "2222")
        owner_file = profiles.profile_dir(self.base, "owner") / "notes.txt"
        result = profiles.check_cross_boundary(self.base, str(owner_file))
        self.assertFalse(result["allowed"])
        self.assertIn("owner", result["reason"])
        # The refusal never leaks what is inside the owner's data.
        self.assertNotIn("notes", result["reason"])

    def test_own_data_is_allowed(self):
        self.assertTrue(self._enrol()["ok"])
        profiles.switch_profile(self.base, "guest", "2222")
        own_file = profiles.profile_dir(self.base, "guest") / "notes.txt"
        self.assertTrue(profiles.check_cross_boundary(self.base, str(own_file))["allowed"])

    def test_manifest_action_refusal(self):
        self.assertTrue(self._enrol()["ok"])
        profiles.switch_profile(self.base, "guest", "2222")
        result = profiles.check_action_allowed(self.base, "send")
        self.assertFalse(result["allowed"])
        self.assertIn("owner", result["reason"])

    def test_owner_browser_profile_refused_for_guest(self):
        refusal = profiles.refuse_owner_browser_as(
            self.base, "guest", "Default")
        self.assertIsNotNone(refusal)
        self.assertTrue(refusal["refused"])

    def test_browser_profiles_are_separate(self):
        self.assertEqual(profiles.browser_profile_for(self.base, "owner"),
                         "Default")
        self.assertNotEqual(
            profiles.browser_profile_for(self.base, "guest"), "Default")


class TestSharing(ProfilesTestBase):
    def test_grant_and_revoke_share(self):
        self.assertTrue(self._enrol()["ok"])
        folder = str(self.base / "shared")
        granted = profiles.grant_share(self.base, folder, owner_pin="1111")
        self.assertTrue(granted["ok"], granted)
        self.assertIn(folder, profiles.shared_paths_for(self.base, "guest"))
        self.assertTrue(profiles.is_shared_path(
            self.base, folder + "/photo.jpg", "guest"))
        dropped = []
        revoked = profiles.revoke_share(
            self.base, folder, owner_pin="1111",
            drop_index_rows_fn=lambda slug, path: dropped.append((slug, path)) or True)
        self.assertTrue(revoked["ok"], revoked)
        self.assertTrue(revoked["index_rows_dropped"])
        self.assertEqual(dropped, [("guest", folder)])
        self.assertNotIn(folder, profiles.shared_paths_for(self.base, "guest"))
        self.assertFalse(profiles.is_shared_path(
            self.base, folder + "/photo.jpg", "guest"))

    def test_share_needs_owner_pin(self):
        self.assertTrue(self._enrol()["ok"])
        result = profiles.grant_share(self.base, "/x", owner_pin="9999")
        self.assertFalse(result["ok"])


class TestMigrationAndRemoval(ProfilesTestBase):
    def test_migration_is_offered_never_forced(self):
        (self.base / "assistant.db").write_text("x")
        plan = profiles.migration_plan(self.base)
        self.assertTrue(plan["needed"])
        refused = profiles.perform_migration(self.base, confirm=False)
        self.assertFalse(refused["moved"])
        self.assertTrue((self.base / "assistant.db").exists())

    def test_migration_moves_with_backup(self):
        (self.base / "assistant.db").write_text("x")
        done = profiles.perform_migration(self.base, confirm=True)
        self.assertTrue(done["ok"], done)
        self.assertTrue(done["moved"])
        owner_db = profiles.profile_dir(self.base, "owner") / "assistant.db"
        self.assertTrue(owner_db.exists())
        self.assertTrue((self.base / "backup-before-profiles" / "assistant.db").exists())
        self.assertFalse((self.base / "assistant.db").exists())

    def test_removal_kills_pin_immediately_and_counts_what_goes(self):
        self.assertTrue(self._enrol()["ok"])
        guest_dir = profiles.profile_dir(self.base, "guest")
        (guest_dir / "notes.txt").write_text("hi")
        removed = profiles.remove_profile(self.base, "guest",
                                          owner_pin="1111", delete_data=True)
        self.assertTrue(removed["ok"], removed)
        # Two files go: the note and the profile's PIN file.
        self.assertIn("2 file(s)", removed["disposition"])
        self.assertFalse(guest_dir.exists())
        # The PIN no longer switches anything.
        result = profiles.switch_profile(self.base, "guest", "2222")
        self.assertFalse(result["ok"])
        self.assertIn("no profile", result["reason"])

    def test_removal_needs_owner_pin(self):
        self.assertTrue(self._enrol()["ok"])
        result = profiles.remove_profile(self.base, "guest",
                                         owner_pin="9999")
        self.assertFalse(result["ok"])
        self.assertTrue(profiles.profile_dir(self.base, "guest").exists())

    def test_owner_profile_cannot_be_removed(self):
        result = profiles.remove_profile(self.base, "owner",
                                         owner_pin="1111")
        self.assertFalse(result["ok"])


class TestProfilePaths(ProfilesTestBase):
    def test_resolver_paths_are_per_profile(self):
        owner_db = profiles.profile_db_path(self.base, "owner")
        guest_db = profiles.profile_db_path(self.base, "guest")
        self.assertNotEqual(owner_db, guest_db)
        self.assertEqual(owner_db.parent.name, "owner")
        self.assertEqual(guest_db.parent.name, "guest")
        self.assertEqual(profiles.profile_token_path(self.base, "guest").name,
                         "gemini_token.json")
        self.assertEqual(profiles.profile_ledger_path(self.base, "guest").name,
                         "task_ledger.json")
        self.assertEqual(profiles.profile_index_path(self.base, "guest").name,
                         "disk_index.sqlite3")

    def test_disk_index_respects_per_profile_dir(self):
        from core import disk_index
        try:
            disk_index.set_data_dir(profiles.profile_dir(self.base, "guest"))
            self.assertEqual(disk_index._index_db_path(),
                             profiles.profile_index_path(self.base, "guest"))
        finally:
            disk_index.set_data_dir(None)
        self.assertEqual(disk_index._index_db_path().name,
                         "disk_index.sqlite3")


class TestBootWiring(ProfilesTestBase):
    """Phase 15 fix-up (15.5): the app boot path selects the active
    profile's root (plan §5f criterion 1) — apply_active_profile
    in main.py, and every store's default resolves through the
    resolver, with zero bare DATA_DIR/DB_PATH uses on the live
    path outside the resolver."""

    def setUp(self):
        super().setUp()
        import os
        self._saved_data_dir = None
        from core import config as _config
        self._saved_data_dir = _config.DATA_DIR
        _config.DATA_DIR = self.base
        self._saved_memories_env = os.environ.pop("VYUK_MEMORIES_DIR", None)

    def tearDown(self):
        from core import config as _config
        from core import disk_index as _di
        from core.memory import memory_files as _mf
        _config.DATA_DIR = self._saved_data_dir
        _di.set_data_dir(None)
        _mf.set_memories_dir(None)
        import os
        if self._saved_memories_env is None:
            os.environ.pop("VYUK_MEMORIES_DIR", None)
        else:
            os.environ["VYUK_MEMORIES_DIR"] = self._saved_memories_env
        super().tearDown()

    def _stores_under(self, root):
        """All five live-path stores resolve under `root`."""
        from core import disk_index as _di
        from core.brain.task_ledger import default_ledger_path
        from core.google_services_token import _token_path
        from core.memory import memory_files as _mf
        from core.memory.memory import MemoryStore
        store = MemoryStore()
        self.assertEqual(str(store.db_path),
                         str(Path(root) / "assistant.db"))
        self.assertEqual(default_ledger_path(),
                         Path(root) / "task_ledger.json")
        self.assertEqual(_di._index_db_path(),
                         Path(root) / "disk_index.sqlite3")
        self.assertEqual(Path(_mf.memories_dir()),
                         Path(root) / "memories")
        self.assertEqual(_token_path(), Path(root) / "google_token.json")

    def test_boot_points_guest_stores_at_guest_root(self):
        self._enrol(name="Priya", pin="2222")
        profiles._set_active(self.base, profiles.GUEST_SLUG)
        root = profiles.apply_active_profile()
        self.assertEqual(root, profiles.profile_dir(self.base, "guest"))
        self._stores_under(root)

    def test_boot_points_owner_at_base_before_migration(self):
        # Owner active, no owner root dir (not yet migrated, D6) —
        # the live path stays on the single data dir.
        import shutil
        shutil.rmtree(profiles.profile_dir(self.base, "owner"))
        profiles._set_active(self.base, profiles.OWNER_SLUG)
        root = profiles.apply_active_profile()
        self.assertEqual(root, self.base)
        self._stores_under(self.base)

    def test_boot_without_registry_stays_on_base(self):
        import shutil
        shutil.rmtree(self.base / "profiles")
        root = profiles.apply_active_profile()
        self.assertEqual(root, self.base)
        self._stores_under(self.base)

    def test_boot_never_blocks(self):
        # A corrupt active.json is owner-by-default, not a crash.
        (self.base / "profiles" / "active.json").write_text("{not json")
        root = profiles.apply_active_profile()
        self.assertEqual(root, profiles.profile_dir(self.base, "owner"))

    def test_boot_block_in_main_calls_apply_active_profile(self):
        main_src = (Path(__file__).resolve().parent.parent
                    / "main.py").read_text(encoding="utf-8")
        start = main_src.index("# Second person (Phase 15, 15.5)")
        end = main_src.index("# Install-tree integrity", start)
        block = main_src[start:end]
        self.assertIn("apply_active_profile", block)
        # The boot block names no bare data dir itself — the
        # resolver owns that (the safe-mode DATA_DIR use lives
        # in a different block of main(), and is the base dir
        # the resolver starts from, not a store path).
        self.assertNotIn("DATA_DIR", block)
        self.assertNotIn("DB_PATH", block)

    def test_store_defaults_go_through_the_resolver(self):
        import inspect
        from core.brain.task_ledger import default_ledger_path
        from core.google_services_token import _token_path
        from core.memory import memory_files as _mf
        from core.memory.memory import _default_db_path
        for fn in (default_ledger_path, _token_path,
                   _default_db_path, _mf.memories_dir,
                   profiles.apply_active_profile,
                   profiles.effective_data_dir):
            self.assertIn("effective_data_dir", inspect.getsource(fn),
                          fn.__qualname__)
        # The defaults name no bare DATA_DIR/DB_PATH in CODE (a bare
        # use is an ast Name/Attribute reference — docstring words
        # saying "DATA_DIR/..." do not count). This is the §5f grep,
        # as a test: zero bare uses on the live path outside the
        # profile resolver itself.
        import ast
        for fn in (default_ledger_path, _token_path,
                   _default_db_path, _mf.memories_dir):
            tree = ast.parse(inspect.getsource(fn))
            bare = [n for n in ast.walk(tree)
                    if isinstance(n, ast.Name)
                    and n.id in ("DATA_DIR", "DB_PATH")
                    or isinstance(n, ast.Attribute)
                    and n.attr in ("DATA_DIR", "DB_PATH")]
            self.assertEqual(bare, [], fn.__qualname__)


if __name__ == "__main__":
    unittest.main()
