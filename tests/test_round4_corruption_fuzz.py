import datetime
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

VARIANTS = {
    "empty": b"",
    "truncated": b'{"a": [1, 2',
    "list": b"[1, 2, 3]",
    "list_of_str": b'["x", "y"]',
    "list_of_dicts": b'[{"id": "a"}, null, "s", 7]',
    "dict_wrong": b'{"profiles": [1], "reminders": {"x": 1},'
                  b' "grants": [1], "changes": {}}',
    "str": b'"hello"',
    "int": b"42",
    "null": b"null",
    "bool": b"true",
    "nonutf8": b'\xff\xfe\x00\x01{"a": 1}',
    "utf16": '{"a": 1}'.encode("utf-16"),
    "bom": b'\xef\xbb\xbf{"a": 1}',
    "huge": b'{"a": "' + b"x" * 200000 + b'"}',
    "deep": (b'{"a":' * 400) + b"1" + (b"}" * 400),
    "garbage": b"not json at all {{{",
}


class CorruptionBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, blob):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(blob)
        return path

    def patch(self, module, name, value):
        old = getattr(module, name)
        setattr(module, name, value)
        self.addCleanup(setattr, module, name, old)


class ProfilesCorruptionTests(CorruptionBase):
    def _setup(self, active_blob, registry=None):
        pdir = self.base / "profiles"
        (pdir / "owner").mkdir(parents=True, exist_ok=True)
        (pdir / "guest").mkdir(parents=True, exist_ok=True)
        if registry is None:
            registry = {"profiles": {
                "owner": {"name": "Owner", "manifest": {}},
                "guest": {"name": "Priya", "manifest": {}}}}
        (pdir / "profiles.json").write_text(json.dumps(registry))
        (pdir / "active.json").write_bytes(active_blob)
        return pdir

    def test_corrupt_active_with_guest_fails_closed(self):
        from core import profiles

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                self._setup(blob)
                self.assertEqual(
                    profiles.active_profile(self.base),
                    profiles.RECOVERED_SLUG)
                self.assertEqual(
                    profiles.effective_data_dir(self.base),
                    self.base / "profiles" / "recovered")
                verdict = profiles.check_action_allowed(
                    self.base, "send")
                self.assertFalse(verdict["allowed"])

    def test_corrupt_active_owner_only_stays_owner(self):
        from core import profiles

        registry = {"profiles": {
            "owner": {"name": "Owner", "manifest": {}}}}
        self._setup(b"{not json", registry=registry)
        (self.base / "profiles" / "guest").rmdir()
        self.assertEqual(profiles.active_profile(self.base), "owner")
        self.assertEqual(
            profiles.effective_data_dir(self.base),
            self.base / "profiles" / "owner")

    def test_valid_guest_active_still_guest(self):
        from core import profiles

        self._setup(b'{"active": "guest"}')
        self.assertEqual(profiles.active_profile(self.base), "guest")
        self.assertEqual(
            profiles.effective_data_dir(self.base),
            self.base / "profiles" / "guest")

    def test_unknown_and_traversal_active_fail_closed(self):
        from core import profiles

        for blob in (b'{"active": "mallory"}',
                     b'{"active": "../owner"}',
                     b'{"active": 123}',
                     b'{"active": ""}'):
            with self.subTest(blob=blob):
                self._setup(blob)
                self.assertEqual(
                    profiles.active_profile(self.base),
                    profiles.RECOVERED_SLUG)

    def test_nondict_registry_entries_do_not_crash(self):
        from core import profiles

        registry = {"profiles": {
            "owner": "notadict",
            "guest": [1, 2],
            "../evil": {"name": "Eve"},
            "x": {"name": "X", "manifest": "nope",
                  "shares": "nope"}}}
        self._setup(b'{"active": "guest"}', registry=registry)
        self.assertIsNone(profiles.resolve_slug(self.base, "Priya"))
        self.assertIn("guest", profiles.who_is_listening(self.base))
        self.assertEqual(
            profiles.shared_paths_for(self.base, "x"), [])
        loaded = profiles._load_registry(self.base)
        self.assertNotIn("../evil", loaded["profiles"])

    def test_audit_nonutf8_does_not_crash(self):
        from core import profiles

        pdir = self.base / "profiles"
        pdir.mkdir(parents=True)
        (pdir / "profile_audit.jsonl").write_bytes(
            b'\xff\xfe bad\n{"ts": "2026-01-01",'
            b' "acting_profile": "owner"}\n[1, 2]\n')
        events = profiles.list_audit_events(self.base)
        self.assertEqual(len(events), 1)


class UndoCorruptionTests(CorruptionBase):
    def test_corrupt_variants_honest_error_and_file_kept(self):
        from core.undo_store import UndoStore, UndoStoreError

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                path = self.write("undo.json", blob)
                store = UndoStore(str(path))
                with self.assertRaises(UndoStoreError):
                    store.records()
                with self.assertRaises(UndoStoreError):
                    store.summary()
                with self.assertRaises(UndoStoreError):
                    store.record("z", change_class="file edit",
                                 before=1, after=2)
                self.assertEqual(path.read_bytes(), blob)

    def test_wrong_schema_entries_honest_error(self):
        from core.undo_store import UndoStore, UndoStoreError

        for blob in (b"[1, 2]", b'["x"]', b"[null]",
                     b'[{"id": "a"}]',
                     b'[{"id": "a", "class": "c",'
                     b' "undoable": true, "history": "no",'
                     b' "before": 1, "after": 2}]'):
            with self.subTest(blob=blob):
                path = self.write("undo.json", blob)
                with self.assertRaises(UndoStoreError):
                    UndoStore(str(path)).summary()
                self.assertEqual(path.read_bytes(), blob)

    def test_valid_store_still_works(self):
        from core.undo_store import UndoStore

        store = UndoStore(str(self.base / "undo.json"))
        store.record("a", change_class="file edit",
                     before="x", after="y")
        self.assertEqual(len(store.records()), 1)
        self.assertTrue(
            store.undo("a", lambda before: True)["undone"])


class SocialLedgerCorruptionTests(CorruptionBase):
    def test_corrupt_variants_quarantine_and_recover(self):
        from core import social_occasions_ledger as social

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                path = self.write("social.json", blob)
                self.assertEqual(
                    social.upcoming_occasions(
                        str(path), "2026-12-14"), [])
                aside = list(self.base.glob("social.json.corrupt-*"))
                if name not in ("dict_wrong", "huge", "deep"):
                    self.assertTrue(aside)
                    self.assertEqual(aside[0].read_bytes(), blob)
                entry = social.add_occasion(
                    str(path), "Priya", "birthday", 1, 2)
                self.assertEqual(entry["person"], "Priya")
                for extra in aside:
                    extra.unlink()

    def test_inner_wrong_schema_does_not_crash(self):
        from core import social_occasions_ledger as social

        payloads = [
            {"occasions": "no", "promises": [], "gifts": [],
             "debts": [], "nudges": []},
            {"occasions": [1, "x", None], "promises": "no",
             "gifts": {}, "debts": [[]], "nudges": 42},
            {"occasions": [{"person": "Priya", "type": "birthday",
                            "month": 13, "day": 40}],
             "promises": [{"id": "p1", "status": "open",
                           "due": "not-a-date", "wait": 7,
                           "until": None, "depends": "x"}],
             "gifts": [],
             "debts": [{"id": "d1", "settled": False,
                        "amount_minor": "lots",
                        "counterparty": "A", "currency": "INR",
                        "direction": "they_owe"}],
             "nudges": [{"person": "Priya",
                         "cadence_days": "weekly",
                         "paused": False,
                         "snoozed_until": 3,
                         "last_contact_logged": "junk"}]},
        ]
        for payload in payloads:
            with self.subTest(payload=str(payload)[:40]):
                path = self.write(
                    "social.json", json.dumps(payload).encode())
                social.upcoming_occasions(str(path), "2026-12-14")
                social.visible_promises(str(path), "2026-12-14")
                social.open_balances(str(path))
                social.nudge_decision(
                    str(path), "Priya", "2026-12-14")

    def test_delete_on_corrupt_store_is_honest(self):
        from core import decision_leaves_t4 as leaves
        from core import social_occasions_ledger as social

        path = self.write("social.json", b"\xff\xfe garbage")
        self.patch(leaves, "_ledger_store_path", lambda: str(path))
        with self.assertRaises(ValueError):
            leaves.social_entry_delete("occasions", "occasions-1")
        self.assertTrue(
            list(self.base.glob("social.json.corrupt-*")))
        social.add_occasion(str(path), "Priya", "birthday", 1, 2)
        result = leaves.social_entry_delete(
            "occasions", "occasions-1")
        self.assertEqual(result["deleted_id"], "occasions-1")


class TokenAndAuditCorruptionTests(CorruptionBase):
    def test_token_snapshot_restore_nonutf8_roundtrip(self):
        from core import google_services_token as gst

        path = self.write("google_token.json", b"\xff\xfe\x00raw")
        self.patch(gst, "_token_path",
                   lambda token_name="google_token.json": path)
        self.patch(gst, "_keyring_token_read",
                   lambda token_name="google_token.json": None)
        self.patch(gst, "_keyring_token_write",
                   lambda token_name, text: False)
        self.patch(gst, "_keyring_token_delete",
                   lambda token_name: (True, ""))
        snapshot = gst._snapshot_token_store("google_token.json")
        path.write_bytes(b"changed")
        self.assertTrue(
            gst._restore_token_store("google_token.json", snapshot))
        self.assertEqual(path.read_bytes(), b"\xff\xfe\x00raw")

    def test_token_is_connected_variants(self):
        from core import google_services_token as gst

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                path = self.write("google_token.json", blob)
                self.patch(
                    gst, "_token_path",
                    lambda token_name="google_token.json", p=path: p)
                self.patch(
                    gst, "_keyring_token_read",
                    lambda token_name="google_token.json": None)
                self.patch(
                    gst, "_keyring_token_write",
                    lambda token_name, text: False)
                self.assertFalse(gst.is_connected("google_token.json"))

    def test_audit_chain_nonutf8_lines_counted_not_crash(self):
        from core import audit_chain

        path = self.write(
            "audit.jsonl",
            b'{"seq": 1}\n\xff\xfe bad bytes\n[1, 2]\n"str"\n')
        self.assertEqual(len(audit_chain._read_lines(path)), 1)
        total, bad = audit_chain._corrupt_lines(path)
        self.assertEqual(total, 4)
        self.assertEqual(len(bad), 3)


class BridgeAndSyncCorruptionTests(CorruptionBase):
    def test_rendezvous_wrong_type_honest_value_error(self):
        from core.browser import bridge_host

        self.patch(bridge_host, "_app_data_dir", lambda: self.base)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                self.write("browser_host.json", blob)
                with self.assertRaises(ValueError):
                    bridge_host.read_rendezvous()
        self.write("browser_host.json", json.dumps(
            {"port": 49152, "token": "abc", "pid": os.getpid(),
             "started": time.time()}).encode())
        data = bridge_host.read_rendezvous()
        self.assertEqual(
            bridge_host.ChannelClient(data).port, 49152)

    def test_two_way_sync_status_and_state_variants(self):
        from core import two_way_sync

        self.patch(two_way_sync, "_STATE_DIR", self.base)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                self.write("pair.json", blob)
                text = two_way_sync.two_way_sync_status()
                self.assertIsInstance(text, str)
                self.assertIsNone(
                    two_way_sync._load_state("a", "b"))


class DiskIndexCorruptionTests(CorruptionBase):
    def test_corrupt_index_quarantined_search_honest(self):
        from core import disk_index

        disk_index.set_data_dir(self.base)
        self.addCleanup(disk_index.set_data_dir, None)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                self.write("disk_index.sqlite3", blob or b"junk")
                self.write("disk_index_roots.json", blob)
                self.assertIsInstance(disk_index._load_roots(), list)
                answer = disk_index.search_indexed_files("hello")
                self.assertIsInstance(answer, str)
                self.assertTrue(answer)


class PermissionAndSchedulerCorruptionTests(CorruptionBase):
    def test_permission_grants_fail_closed_variants(self):
        from core import permission_grants

        path = self.base / "permission_grants.json"
        permission_grants.set_path_override(str(path))
        self.addCleanup(permission_grants.clear_path_override)
        self.addCleanup(permission_grants.reset_corruption_state)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                path.write_bytes(blob)
                permission_grants.reset_corruption_state()
                self.assertEqual(
                    permission_grants.get_state("microphone"),
                    "denied")
                self.assertEqual(
                    permission_grants.get_state("camera"), "denied")
                self.assertNotEqual(
                    permission_grants.get_state("files"), "granted")

    def test_scheduler_quarantines_corrupt_variants(self):
        from core.scheduler import ProactiveScheduler

        now = datetime.datetime.now(datetime.timezone.utc)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                path = self.write("scheduler_reminders.json", blob)
                sched = ProactiveScheduler(store_path=str(path))
                sched._load_and_apply_policy(now)
                self.assertEqual(sched.get_all_reminders(), [])
                for aside in self.base.glob(
                        "scheduler_reminders.json.corrupt-*"):
                    aside.unlink()

    def test_confirm_allowlist_and_events_variants(self):
        from core import always_allow
        from core import confirm_gate_allowlist as cga
        from core import milestones

        allow = self.base / "confirm_allowlist.json"
        paused = self.base / "paused.json"
        events = self.base / "always_allow_events.jsonl"
        miles = self.base / "milestones.jsonl"
        self.patch(cga, "_allowlist_path", lambda: allow)
        self.patch(cga, "_paused_path", lambda: paused)
        self.patch(always_allow, "_events_path", lambda: events)
        milestones._path_override = miles
        self.addCleanup(
            setattr, milestones, "_path_override", None)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                for path in (allow, paused, events, miles):
                    path.write_bytes(blob)
                self.assertIsInstance(cga._load_allowlist(), set)
                self.assertIsInstance(cga._load_paused(), set)
                self.assertFalse(cga.is_allowlisted("send_email"))
                self.assertIsInstance(always_allow.read_events(), list)
                self.assertIsInstance(milestones.read_events(), list)


class LedgerCorruptionTests(CorruptionBase):
    def test_task_ledger_and_receipts_honest_and_kept(self):
        from core.brain.task_ledger import TaskLedger
        from core.tool_receipts_store import ReceiptStore

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                ledger = self.write("task_ledger.json", blob)
                with self.assertRaises(ValueError):
                    TaskLedger(str(ledger)).all_records()
                self.assertEqual(ledger.read_bytes(), blob)
                receipts = self.write("tool_receipts.jsonl", blob)
                if name == "empty":
                    self.assertEqual(
                        ReceiptStore(receipts).attempts(), [])
                else:
                    with self.assertRaises(ValueError):
                        ReceiptStore(receipts).attempts()
                self.assertEqual(receipts.read_bytes(), blob)

    def test_terms_never_pass_on_corrupt(self):
        from core import terms

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                self.write("terms_acceptance_v565.json", blob)
                self.assertIsNone(
                    terms.get_acceptance(str(self.base)))
                self.assertFalse(terms.may_proceed(str(self.base)))


class StoreSweepCorruptionTests(CorruptionBase):
    def test_senses_timeline_variants(self):
        from core import senses_log

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                self.write("senses_timeline.jsonl", blob)
                self.write("timeline_settings.json", blob)
                settings = senses_log.timeline_settings(
                    data_dir=self.base)
                self.assertFalse(settings["opt_in"])
                self.assertIsInstance(
                    senses_log.read_timeline(
                        "2020-01-01", "2030-01-01",
                        data_dir=self.base), list)
                senses_log.compact_timeline(30, data_dir=self.base)
                self.write("senses_timeline.jsonl", blob)
                senses_log.forget_timeline_day(
                    "2026-01-01", data_dir=self.base)

    def test_personal_skills_index_variants(self):
        from core import personal_skills

        lib = personal_skills.PersonalLibrary(root=self.base)
        lib.index_path.parent.mkdir(parents=True, exist_ok=True)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                lib.index_path.write_bytes(blob)
                self.assertEqual(lib.list_skills(), [])

    def test_planner_plans_routines_variants(self):
        from core.brain import planner, planner_storage

        plans = self.base / "plans.json"
        routines = self.base / "routines.json"
        self.patch(planner, "_PLANS_PATH", plans)
        self.patch(planner, "_ROUTINES_PATH", routines)
        self.addCleanup(planner_storage.reset_corruption_state)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                plans.write_bytes(blob)
                routines.write_bytes(blob)
                planner_storage.reset_corruption_state()
                self.assertIsInstance(
                    planner_storage._load_plans()[0], list)
                self.assertIsInstance(
                    planner_storage._load_routines()[0], list)

    def test_step_sequence_routines_variants(self):
        from core import step_sequence

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                self.write("routines.json", blob)
                self.assertIsInstance(
                    step_sequence.list_sequences(
                        data_dir=self.base), list)

    def test_watches_variants(self):
        from core import skills_web_watch as watch

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                self.write("watches.json", blob)
                self.assertIsInstance(
                    watch._load_watch_store(data_dir=self.base), dict)
                self.assertIsInstance(
                    watch.list_watches_sentence(
                        data_dir=self.base), str)

    def test_skill_trust_and_kill_variants(self):
        from core import skill_signing

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                trust = self.write("skill_trust_store.json", blob)
                kill = self.write("skill_kill_list.json", blob)
                self.assertFalse(
                    skill_signing.is_trusted(str(trust), "key1"))
                self.assertIsInstance(
                    skill_signing.is_revoked(str(kill), "key1"), bool)

    def test_skill_gate_declared_wrong_types(self):
        from core import skill_gate_scan

        for blob in (b'{"capabilities": "send_email"}',
                     b'["send_email"]', b'"send_email"',
                     b"\xff\xfe{}", b""):
            with self.subTest(blob=blob):
                self.write("skill-manifest.json", blob)
                grants, _version = skill_gate_scan._read_declared(
                    self.base)
                self.assertEqual(grants, [])

    def test_people_graph_honest_error_and_quarantine(self):
        from core import social_people_graph as graph

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                path = self.write("people_graph.json", blob)
                with self.assertRaises(graph.GraphError):
                    graph.load_graph(str(path))
                self.assertTrue(list(
                    self.base.glob("people_graph.json.corrupt-*")))
                for aside in self.base.glob(
                        "people_graph.json.corrupt-*"):
                    aside.unlink()

    def test_updater_records_variants(self):
        from core.health import updater_records

        self.patch(updater_records, "_data_dir", lambda: self.base)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                for filename in ("update_bad_versions.json",
                                 "update_startup_notice.json",
                                 "update_last_rollback.json"):
                    self.write(filename, blob)
                self.assertEqual(updater_records.bad_versions(), [])
                self.assertIsNone(
                    updater_records.read_startup_notice())
                self.assertIsNone(updater_records.last_rollback())
                self.assertTrue(
                    updater_records.is_version_bad("1.0.0"))

    def test_safemode_and_backup_manifest_variants(self):
        from core import backup, safemode

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                manifest = self.write("install_manifest.json", blob)
                verdict = safemode.verify_install(
                    str(self.base), str(manifest))
                self.assertFalse(verdict["ok"])
                bundle = self.base / "bundle.zip"
                with zipfile.ZipFile(bundle, "w") as archive:
                    archive.writestr(backup.MANIFEST_NAME, blob)
                self.assertFalse(
                    backup.verify_bundle(str(bundle))["ok"])


class DatabaseAndEnvCorruptionTests(CorruptionBase):
    def test_memory_db_garbage_quarantined(self):
        from core.memory.memory import MemoryStore

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                db = self.write("assistant.db", blob)
                store = MemoryStore(str(db))
                if blob:
                    self.assertTrue(store.corrupt_db_detected)
                for aside in self.base.glob("assistant.db.corrupt-*"):
                    aside.unlink()

    def test_cost_ledger_db_variants(self):
        from core.cost_ledger import CostLedger

        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                db = self.write("cost.db", blob)
                result = CostLedger(
                    str(db)).get_persisted_daily_cloud_requests()
                self.assertTrue(
                    result is None or isinstance(result, int))

    def test_env_file_variants(self):
        from core import config_env

        self.patch(config_env, "_project_root", lambda: self.base)
        self.addCleanup(os.environ.pop, "VYUK_TEST_K1", None)
        for name, blob in VARIANTS.items():
            with self.subTest(variant=name):
                self.write(
                    ".env",
                    blob + b"\nVYUK_TEST_K1=hello\nBAD LINE\n=X\n")
                os.environ.pop("VYUK_TEST_K1", None)
                config_env.load_env_file()
                self.assertEqual(
                    config_env._stored_env_file_value("VYUK_TEST_K1"),
                    "hello")


if __name__ == "__main__":
    unittest.main()
