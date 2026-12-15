import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
for _name, _path in (
        ("voice_assistant", str(ROOT)),
        ("voice_assistant.core", str(ROOT / "core")),
        ("voice_assistant.gui", str(ROOT / "gui"))):
    if _name not in sys.modules:
        _pkg = types.ModuleType(_name)
        _pkg.__path__ = [_path]
        sys.modules[_name] = _pkg

VARIANTS = [
    b"", b"{trunc", b"[1,2]", b'"x"', b"42", b"null", b"true",
    b"\xff\xfe{}", '{"a": 1}'.encode("utf-16"),
    b"\xef\xbb\xbf{}", b'{"a":' * 400 + b"1" + b"}" * 400,
    b"not json {{{",
]


class Base(unittest.TestCase):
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

    def quarantined(self, name):
        return list(self.base.glob(name + ".corrupt-*"))


class UpdaterStoreTests(Base):
    def test_offer_variants_and_wrong_types(self):
        from core.health import updater_quiet_check as uq
        for blob in VARIANTS:
            with self.subTest(blob=blob[:20]):
                self.write("update_offer.json", blob)
                self.assertIsNone(uq.read_offer(self.base))
        self.write("update_offer.json", json.dumps({
            "version": ["9"], "notes": {"x": 1}}).encode())
        self.assertIsNone(uq.read_offer(self.base))
        self.write("update_offer.json", json.dumps({
            "version": "9.9.9", "notes": "n" * 9000,
            "download_url": "file:///etc/passwd",
            "applies": "yes"}).encode())
        offer = uq.read_offer(self.base)
        self.assertEqual(len(offer["notes"]), 4000)
        self.assertIsNone(offer["download_url"])
        self.assertTrue(offer["applies"])

    def test_offer_and_last_check_huge_capped(self):
        from core.health import updater_quiet_check as uq
        self.write("update_offer.json",
                   b'{"version":"9.9","notes":"' + b"x" * 2000000 + b'"}')
        self.assertIsNone(uq.read_offer(self.base))
        self.write("update_last_check.json",
                   b'{"checked_at":"2026-01-01T00:00:00+00:00",'
                   b'"result":{"x":"' + b"y" * 2000000 + b'"}}')
        self.assertIsNone(uq.read_last_check(self.base))

    def test_future_last_check_is_due(self):
        from core.health import updater_quiet_check as uq
        future = datetime.now(timezone.utc) + timedelta(days=3650)
        self.write("update_last_check.json", json.dumps({
            "checked_at": future.isoformat(), "state": "up_to_date",
        }).encode())
        due, _reason = uq.quiet_check_due(data_dir=self.base)
        self.assertTrue(due)

    def test_cohorts_internal_variants_fail_closed(self):
        from core.health import updater_policy as up
        for blob in VARIANTS:
            with self.subTest(blob=blob[:20]):
                self.write("update_cohorts.json", blob)
                self.write("update_internal.json", blob)
                self.assertEqual(up.opted_in_cohorts(self.base), [])
                self.assertFalse(up.is_internal_install(self.base))
        self.write("update_cohorts.json", json.dumps(
            {"cohorts": ["internal", "early", 7, None]}).encode())
        self.assertEqual(up.opted_in_cohorts(self.base), ["early"])
        self.write("update_internal.json", b'{"internal": "true"}')
        self.assertFalse(up.is_internal_install(self.base))

    def test_corrupt_cohorts_quarantined_before_overwrite(self):
        from core.health import updater_policy as up
        self.write("update_cohorts.json", b"{user data")
        out = up.set_cohort_opt_in("early", True, self.base)
        self.assertTrue(out["ok"])
        kept = self.quarantined("update_cohorts.json")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_bytes(), b"{user data")

    def test_corrupt_internal_quarantined_before_overwrite(self):
        from core.health import updater_policy as up
        self.write("update_internal.json", b"\xff\xfe marker")
        out = up.set_internal_install(True, self.base)
        self.assertTrue(out["ok"])
        self.assertTrue(up.is_internal_install(self.base))
        self.assertEqual(len(self.quarantined("update_internal.json")), 1)

    def test_install_id_corrupt_quarantined_and_huge_rejected(self):
        from core.health import updater_policy as up
        self.write("update_install_id", b"\xff" * 50)
        fresh = up.install_id(self.base)
        self.assertEqual(len(fresh), 32)
        self.assertEqual(len(self.quarantined("update_install_id")), 1)
        self.write("update_install_id", b"ab" * 100000)
        fresh = up.install_id(self.base)
        self.assertEqual(len(fresh), 32)

    def test_huge_version_component_refused(self):
        from core.version import parse_version, version_newer
        self.assertIsNone(parse_version("9" * 5000 + ".0"))
        self.assertIsNone(parse_version("1." * 100 + "1"))
        self.assertFalse(version_newer("9" * 5000, "1.0.0"))
        self.assertEqual(parse_version("1.0.0"), (1, 0, 0))

    def test_restore_inventory_confined(self):
        from core.health.updater_apply import _restore_from_backup
        root = self.base / "root"
        backup = self.base / "backup"
        root.mkdir()
        backup.mkdir()
        outside = self.base / "outside.txt"
        outside.write_text("keep")
        failures = _restore_from_backup(
            root, backup, ["../outside.txt", 42, None, "/etc/passwd"])
        self.assertTrue(outside.exists())
        self.assertEqual(len(failures), 2)

    def test_confined_child(self):
        from core.health.updater_paths import _confined_child
        self.assertIsNone(_confined_child(self.base, "../x"))
        self.assertIsNone(_confined_child(self.base, "/etc"))
        self.assertIsNone(_confined_child(self.base, 42))
        self.assertIsNotNone(_confined_child(self.base, "update_backup/1"))


class SecretsTests(Base):
    def setUp(self):
        super().setUp()
        from core import secrets_store
        self.ss = secrets_store
        secrets_store.set_key_dir(self.base / "keys")
        secrets_store.force_backend("machine-key")
        self.addCleanup(secrets_store.force_backend, None)
        self.addCleanup(secrets_store.set_key_dir, None)

    def test_roundtrip_still_works(self):
        env = self.ss.protect_text("hello")
        self.assertEqual(self.ss.unprotect_text(env), "hello")

    def test_malformed_envelopes_raise_value_error(self):
        for blob in [b"VYUKENC1:machine-key:!!!",
                     b"VYUKENC1:machine-key:",
                     b"VYUKENC1:unknown:AAAA",
                     b"VYUKENC1:machine-key:" + b"A" * 2000000,
                     None, 42, ["x"]]:
            with self.subTest(blob=repr(blob)[:40]):
                with self.assertRaises(ValueError):
                    self.ss.unprotect_bytes(blob)
        with self.assertRaises(ValueError):
            self.ss.unprotect_text("VYUKENC1:machine-key:\u00e9\u00e9")

    def test_huge_key_file_is_corrupt_not_read_wholesale(self):
        keys = self.base / "keys"
        keys.mkdir()
        (keys / ".vyuk_secret_key").write_bytes(b"A" * 5000000)
        self.ss._key_cache.clear()
        with self.assertRaises(self.ss.CorruptMachineKeyError):
            self.ss.protect_text("x")

    def test_delete_huge_envelope_refused(self):
        self.assertFalse(self.ss.delete_protected(
            envelope=b"VYUKENC1:keyring:" + b"A" * 2000000))


class AnticipationTests(Base):
    def setUp(self):
        super().setUp()
        from core import w7_wiring_anticipation as ant
        self.ant = ant
        self.old = ant._ANTICIPATION_ROUTINES_PATH
        ant._ANTICIPATION_ROUTINES_PATH = (
            self.base / "anticipation_routines.json")
        self.addCleanup(
            setattr, ant, "_ANTICIPATION_ROUTINES_PATH", self.old)

    def test_variants_and_wrong_types(self):
        for blob in VARIANTS:
            with self.subTest(blob=blob[:20]):
                self.write("anticipation_routines.json", blob)
                self.assertEqual(self.ant._load_routine_entries(), [])
        self.write("anticipation_routines.json", json.dumps([
            {"name": "r", "trigger": "t", "actions": "abc"},
            {"name": {"x": 1}, "trigger": ["t"], "actions": {"a": 1}},
            {"name": "ok", "trigger": "t", "actions": ["a"]},
        ]).encode())
        entries = self.ant._load_routine_entries()
        self.assertEqual([e.name for e in entries], ["ok"])

    def test_huge_file_capped(self):
        self.write("anticipation_routines.json", json.dumps([
            {"name": "r%d" % i, "trigger": "t", "actions": ["a"]}
            for i in range(50000)]).encode())
        self.assertEqual(self.ant._load_routine_entries(), [])

    def test_corrupt_quarantined_before_save(self):
        from core import anticipation
        self.write("anticipation_routines.json", b"{user routines")
        store = self.ant._PersistingRoutineStore()
        store.create(anticipation.Routine(
            name="n", trigger="t", actions=["a"]))
        kept = self.quarantined("anticipation_routines.json")
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_bytes(), b"{user routines")


class PhoneCompanionCoachTests(Base):
    def test_phone_seen_bounded_and_typed(self):
        from core import phone_link
        self.write("phone_notifications_seen.json", json.dumps(
            [["nested"], {"a": 1}, "x" * 1000, "0123456789abcdef"]
            + list(range(1000))).encode())
        self.assertEqual(phone_link._load_seen_ids(self.base),
                         {"0123456789abcdef"})

    def test_phone_seen_corrupt_quarantined_before_save(self):
        from core import phone_link
        self.write("phone_notifications_seen.json", b"{corrupt")
        phone_link._save_seen_ids({"0123456789abcdef"}, self.base)
        self.assertEqual(
            len(self.quarantined("phone_notifications_seen.json")), 1)

    def test_companion_client_json_capped(self):
        from core.companion_client import CompanionClient
        self.assertIsNone(CompanionClient._json(b"x" * 2000000))
        self.assertIsNone(CompanionClient._json(None))
        self.assertEqual(CompanionClient._json(b'{"a": 1}'), {"a": 1})

    def test_coach_inputs_bounded(self):
        from core import coach
        self.assertLessEqual(len(coach.suggest(limit=10 ** 9)), 20)
        self.assertEqual(coach.suggest(limit=-5), [])
        self.assertEqual(coach.context_for("x" * 100000), "home")
        self.assertIsNone(coach.answer_how_do_i("z" * 100000))


class QSettingsTests(Base):
    def test_coerce_wrong_types_and_non_finite(self):
        from core import config_spec as cs
        self.assertEqual(cs._qsettings_coerce("nan", float, 1.0), 1.0)
        self.assertEqual(cs._qsettings_coerce("inf", float, 1.0), 1.0)
        self.assertEqual(
            cs._qsettings_coerce(float("inf"), int, 7), 7)
        self.assertEqual(cs._qsettings_coerce(["x"], bool, True), True)
        self.assertEqual(cs._qsettings_coerce({"a": 1}, str, "d"), "d")
        self.assertEqual(len(cs._qsettings_coerce(
            list(range(50000)), list, [])), 10000)
        self.assertIsNone(cs._qsettings_coerce(b"x" * 100000, object, None))
        with self.assertRaises(ValueError):
            cs._qsettings_coerce_for_write("nan", float, "k")

    def test_huge_conf_is_corruption_not_a_hang(self):
        from core import config_spec as cs
        path = self.write("Nova.conf", b"[x]\na=" + b"y" * 9000000)
        self.assertIsNotNone(cs._qsettings_file_problem(str(path)))

    def test_palette_and_pins_normalise_bounded(self):
        from gui.palette_recents import _normalise as recents
        from gui.skill_pins import _normalise as pins
        huge = [{"action_id": "a%d" % i, "label": "L" * 1000}
                for i in range(100000)]
        out = recents(huge)
        self.assertEqual(len(out), 8)
        self.assertLessEqual(len(out[0]["label"]), 200)
        self.assertEqual(recents([None, {"action_id": ["x"],
                                         "label": "y"}, "z"]), [])
        out = pins(["t%d" % i for i in range(100000)] + [None, ["x"]])
        self.assertEqual(len(out), 1000)


class GuiStoreTests(Base):
    def test_missed_approvals_sanitised_and_quarantined(self):
        from gui import pending_approval as pa
        self.write("missed_approvals.json", json.dumps(
            [{"task_id": "1", "summary": "s" * 5000}, "junk", 7]
            + [{"task_id": str(i)} for i in range(500)]).encode())
        entries = pa.list_missed_approvals(data_dir=self.base)
        self.assertLessEqual(len(entries), 200)
        self.assertLessEqual(len(entries[0]["summary"]), 1000)
        self.write("missed_approvals.json", b"{corrupt missed")
        pa.record_missed_approval(
            "9", {"tool": "t", "label": "l"}, data_dir=self.base)
        self.assertEqual(
            len(self.quarantined("missed_approvals.json")), 1)

    def test_conversations_meta_wrong_value_types(self):
        try:
            from PySide6.QtWidgets import QApplication
        except Exception:
            self.skipTest("no Qt")
        app = QApplication.instance() or QApplication([])
        from gui import window_chat_conversations as wcc
        self.write("conversations_meta.json", json.dumps({
            "2026-01-01": "not-a-dict",
            "2026-01-02": {"pinned": "yes", "title": ["x"]},
            "2026-01-03": {"pinned": True, "title": "T" * 500},
        }).encode())
        old = wcc._meta_path
        wcc._meta_path = lambda: self.base / "conversations_meta.json"
        try:
            dlg = wcc.ConversationsDialog.__new__(
                wcc.ConversationsDialog)
            meta = dlg._load_meta()
        finally:
            wcc._meta_path = old
        self.assertNotIn("2026-01-01", meta)
        self.assertFalse(meta["2026-01-02"]["pinned"])
        self.assertEqual(len(meta["2026-01-03"]["title"]), 200)
        self.assertIsNotNone(app)

    def test_activity_log_tail_bounded(self):
        from gui.window_today import read_confirmations_today
        path = self.write(
            "activity.log",
            b"junk line\n" * 500000
            + b"2026-12-15T10:00:00 | confirm_gate | tool_x: "
              b"APPROVED (ok)\n")
        out = read_confirmations_today(
            activity_path=path,
            day=datetime(2026, 12, 15).date())
        self.assertTrue(out["available"])


if __name__ == "__main__":
    unittest.main()
