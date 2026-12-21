import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile

from core import portability as P
from core import settings_portability as S
from core.backup import encrypt_backup_blob

PASS = "pw12345"


def craft(path, entries):
    manifest = {
        "format": P.BUNDLE_FORMAT,
        "exported_at": "2026-01-01T00:00:00Z",
        "settings_keys": sorted(
            json.loads(entries["settings.json"]).keys()),
        "memory_files": sorted(
            k for k in entries if k.startswith("memories/")),
        "milestone_lines": len(
            entries.get("milestones.jsonl", b"").decode(
                "utf-8", "replace").splitlines()),
        "milestones_skipped_malformed": 0,
        "hashes": {k: hashlib.sha256(v).hexdigest()
                   for k, v in entries.items()},
    }
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        for name, blob in entries.items():
            zf.writestr(name, blob)
        zf.writestr("manifest.json", json.dumps(manifest))
    with open(path, "wb") as fh:
        fh.write(encrypt_backup_blob(inner.getvalue(), PASS))
    return path


class Store:
    def __init__(self, values=None):
        self.v = dict(values or {})

    def allKeys(self):
        return list(self.v)

    def value(self, key):
        return self.v[key]

    def setValue(self, key, value):
        self.v[key] = value

    def remove(self, key):
        self.v.pop(key, None)

    def sync(self):
        return True


class Round48ExportImportDeep4(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.data = os.path.join(self.root, "data")
        os.makedirs(os.path.join(self.data, "memories"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_telemetry_model_name_and_state_never_travel_bundle(self):
        for settings in (
                {"telemetry_enabled": True},
                {"watchers/camera": True},
                {"chat/composer_draft": "draft"},
                {"geometry": "blob"}):
            with self.assertRaises(ValueError, msg=repr(settings)):
                P.export_bundle(
                    self.data, settings,
                    os.path.join(self.root, "c.vyuk"),
                    passphrase=PASS)
            store = {}
            with self.assertRaises(ValueError, msg=repr(settings)):
                P.apply_settings(settings, store)
            self.assertEqual(store, {})
        bundle = craft(
            os.path.join(self.root, "consent.vyuk"),
            {"settings.json": b'{"telemetry_enabled": true}',
             "milestones.jsonl": b""})
        self.assertFalse(P.verify_bundle(bundle, passphrase=PASS)["ok"])
        target = os.path.join(self.root, "target")
        os.makedirs(target)
        report = P.import_bundle(bundle, target, passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertIsNone(report["settings"])
        report = P.export_bundle(
            self.data,
            {"watchers/enabled": True, "memory/view": "list",
             "theme": "Cyan"},
            os.path.join(self.root, "ok.vyuk"), passphrase=PASS)
        self.assertEqual(report["settings_keys"], 3)
        self.assertTrue(P.verify_bundle(
            os.path.join(self.root, "ok.vyuk"),
            passphrase=PASS)["ok"])

    def test_hostile_memory_and_milestone_sections_refused(self):
        bundle = craft(
            os.path.join(self.root, "hostile.vyuk"),
            {"settings.json": b'{"theme": "Cyan"}',
             "milestones.jsonl": b'not json\n{"no_event": 1}\n',
             "memories/evil.txt": b"hello",
             "memories/.env": b"SECRET=1",
             "memories/binary.md": b"\xff\xfe binary"})
        check = P.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        target = os.path.join(self.root, "target")
        os.makedirs(target)
        with open(os.path.join(target, "milestones.jsonl"),
                  "wb") as fh:
            fh.write(b'{"event": "kept"}\n')
        report = P.import_bundle(bundle, target, passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertEqual(report["memory_files"], 0)
        with open(os.path.join(target, "milestones.jsonl"),
                  "rb") as fh:
            self.assertEqual(fh.read(), b'{"event": "kept"}\n')
        self.assertFalse(os.path.exists(
            os.path.join(target, "memories", ".env")))

    def test_bundle_settings_value_shapes_refused(self):
        for settings in (
                {"theme": "Cyan\u202eevil"},
                {"note": "x" * 300000},
                {"nested": {"deep": {"deeper": [1, {"x": b"y"}]}}},
                {"when": float("inf")}):
            with self.assertRaises(ValueError, msg=repr(settings)[:60]):
                P.export_bundle(
                    self.data, settings,
                    os.path.join(self.root, "s.vyuk"),
                    passphrase=PASS)
            store = {}
            with self.assertRaises(ValueError, msg=repr(settings)[:60]):
                P.apply_settings(settings, store)
            self.assertEqual(store, {})
        bundle = craft(
            os.path.join(self.root, "shapes.vyuk"),
            {"settings.json": json.dumps(
                {"theme": "Cyan\u202eevil"}).encode("utf-8"),
             "milestones.jsonl": b""})
        self.assertFalse(P.verify_bundle(bundle, passphrase=PASS)["ok"])

    def test_export_missing_data_folder_named_in_bundle(self):
        out = os.path.join(self.root, "m.vyuk")
        report = P.export_bundle(
            os.path.join(self.root, "missing"),
            {"theme": "Cyan"}, out, passphrase=PASS)
        self.assertTrue(any(
            "data folder missing" in item
            for item in report["memories_unreadable"]))
        check = P.verify_bundle(out, passphrase=PASS)
        self.assertTrue(check["ok"])
        self.assertTrue(any(
            "data folder missing" in item
            for item in check["manifest"]["incomplete"]))
        target = os.path.join(self.root, "target")
        os.makedirs(target)
        imported = P.import_bundle(out, target, passphrase=PASS)
        self.assertTrue(any(
            "incomplete in bundle" in item
            for item in imported["missing"]))

    def test_apply_settings_partial_and_sync_failure_rolled_back(self):
        class Failing(Store):
            def setValue(self, key, value):
                if key == "theme":
                    raise RuntimeError("boom")
                self.v[key] = value

        store = Failing({"density": "comfortable"})
        with self.assertRaises(RuntimeError):
            P.apply_settings(
                {"density": "compact", "theme": "Cyan"}, store)
        self.assertEqual(store.v, {"density": "comfortable"})

        class NoSync(Store):
            def sync(self):
                return False

        store = NoSync()
        with self.assertRaises(RuntimeError):
            P.apply_settings({"theme": "Cyan"}, store)
        self.assertEqual(store.v, {})

    def test_write_export_file_payload_shapes_refused(self):
        path = os.path.join(self.root, "settings.json")
        for payload in (
                {"settings": ["telemetry/enabled"]},
                {"settings": {"unknown/thing": 1}},
                {"settings": {"theme": "Cyan"}, "note": "hello"},
                {"app": "EVIL", "settings": {"theme": "Cyan"}},
                {"settings": {1: "x"}},
                {"settings": {"theme": 12345}},
                {"settings": {"sounds_enabled": 1}}):
            with self.assertRaises(ValueError, msg=repr(payload)):
                S.write_export_file(path, payload)
            self.assertFalse(os.path.exists(path))
        S.write_export_file(
            path, {"app": "VYUK", "version": "1.0.0",
                   "settings": {"theme": "Cyan"}})
        self.assertTrue(os.path.exists(path))

    def test_export_clamped_values_named(self):
        out, skipped = S.exportable_settings(Store({
            "pulse/refresh_ms": 999999,
            "appearance/font_scale": "99",
            "theme": "Cyan"}))
        self.assertEqual(out["pulse/refresh_ms"], 60000)
        self.assertEqual(out["appearance/font_scale"], 3.0)
        self.assertEqual(
            sorted(skipped["clamped"]),
            ["appearance/font_scale", "pulse/refresh_ms"])

    def test_deep_nesting_and_huge_numbers_fail_plainly(self):
        deep = 1
        for _ in range(5000):
            deep = [deep]
        planned, skipped = S.plan_import({"skills/pinned": deep})
        self.assertEqual(planned, {})
        self.assertTrue(skipped["secret"] or skipped["invalid"])
        with self.assertRaises(ValueError):
            S.parse_import_payload(
                b'{"settings": {"appearance/font_scale": 1e999}}',
                "1.0.0")
        with self.assertRaises(ValueError):
            S.parse_import_payload(
                b'{"settings": {"theme": "Cyan"},'
                b' "exported_at": 123}', "1.0.0")
        raw = json.dumps({"settings": {
            "k%d" % i: 1 for i in range(5001)}}).encode("utf-8")
        with self.assertRaises(ValueError):
            S.parse_import_payload(raw, "1.0.0")

    def test_apply_import_exact_bool_and_rollback_named(self):
        store = Store()
        with self.assertRaises(ValueError):
            S.apply_import(store, {"sounds_enabled": 1})
        self.assertEqual(store.v, {})

        class Failing(Store):
            def setValue(self, key, value):
                if key == "theme":
                    raise RuntimeError("boom")
                self.v[key] = value

            def remove(self, key):
                raise RuntimeError("cannot remove")

        store = Failing()
        with self.assertRaises(RuntimeError) as caught:
            S.apply_import(
                store, {"sounds_enabled": True, "theme": "Cyan"})
        self.assertIn("could not", str(caught.exception))
        self.assertIn("sounds_enabled", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
