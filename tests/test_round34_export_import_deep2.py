import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile

from core import backup as B
from core import portability as P
from core import settings_portability as S
from core.w10_wiring import (
    apply_portability_settings, collect_portability_settings)

PASS = "correct horse battery"


def craft(path, entries, manifest_extra=None, fmt="vyuk-portability-1"):
    manifest = {
        "format": fmt,
        "exported_at": "2026-01-01T00:00:00Z",
        "hashes": {k: hashlib.sha256(v).hexdigest()
                   for k, v in entries.items()},
    }
    if manifest_extra:
        manifest.update(manifest_extra)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        for name, blob in entries.items():
            zf.writestr(name, blob)
    with open(path, "wb") as fh:
        fh.write(B.encrypt_backup_blob(inner.getvalue(), PASS))
    return path


class ExportImportDeep2(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def data(self, name="data", files=None):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.join(path, "memories"))
        for fname, text in (files or {"a.md": "# a\n"}).items():
            full = os.path.join(path, "memories", fname)
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as fh:
                fh.write(text)
        return path

    def test_nested_and_respelled_secret_keys_refuse(self):
        data = self.data()
        cases = [
            {"prefs": {"api_key": "sk-x"}},
            {"prefs": [{"token": "x"}]},
            {"api-key": "sk-x"},
            {"auth.token": "x"},
            {"bearer": "x"},
            {"webhook_url": "https://example.invalid/hook"},
            {"voice_pin": "1234"},
        ]
        for index, settings in enumerate(cases):
            with self.assertRaises(ValueError, msg=repr(settings)):
                B.create_backup(
                    data, settings,
                    os.path.join(self.root, "s%d.bak" % index),
                    passphrase=PASS)
            with self.assertRaises(ValueError, msg=repr(settings)):
                P.export_bundle(
                    data, settings,
                    os.path.join(self.root, "sp%d.bak" % index),
                    passphrase=PASS)
        report = B.create_backup(
            data, {"token_budget": 5, "theme": "dark"},
            os.path.join(self.root, "ok.bak"), passphrase=PASS)
        self.assertEqual(report["settings_keys"], 2)

    def test_crafted_bundle_cannot_plant_secret_settings(self):
        bundle = craft(
            os.path.join(self.root, "plant.bak"),
            {"settings.json": b'{"prefs": {"api_key": "sk-x"}}',
             "milestones.jsonl": b""})
        self.assertFalse(P.verify_bundle(
            bundle, passphrase=PASS)["ok"])
        self.assertFalse(B.verify_bundle(
            bundle, passphrase=PASS)["ok"])
        target = os.path.join(self.root, "target")
        os.makedirs(target)
        report = P.import_bundle(bundle, target, passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertIsNone(report["settings"])
        store = {}
        with self.assertRaises(ValueError):
            P.apply_settings({"api_key": "sk-x"}, store)
        self.assertEqual(store, {})

    def test_case_colliding_memories_named_and_bundle_verifies(self):
        data = self.data(files={
            "A.md": "upper", "a.md": "lower", "keep.md": "keep"})
        out = os.path.join(self.root, "case.bak")
        report = B.create_backup(
            data, {"x": 1}, out, passphrase=PASS)
        self.assertEqual(report["memory_files"], 1)
        self.assertEqual(
            len([item for item in report["memories_unreadable"]
                 if "collides" in item]), 2)
        self.assertTrue(B.verify_bundle(
            out, passphrase=PASS)["ok"])
        out = os.path.join(self.root, "casep.bak")
        report = P.export_bundle(
            data, {"x": 1}, out, passphrase=PASS)
        self.assertEqual(report["memory_files"], 1)
        self.assertTrue(P.verify_bundle(
            out, passphrase=PASS)["ok"])

    def test_linked_memory_subfolder_and_missing_data_named(self):
        data = self.data()
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "secret.md"), "w") as fh:
            fh.write("outside\n")
        os.symlink(outside, os.path.join(data, "memories", "sub"))
        report = B.create_backup(
            data, {"x": 1}, os.path.join(self.root, "link.bak"),
            passphrase=PASS)
        self.assertTrue(any(
            "sub" in item and "link" in item
            for item in report["memories_unreadable"]))
        report = P.export_bundle(
            os.path.join(self.root, "no-such-data"), {"x": 1},
            os.path.join(self.root, "missing.bak"),
            passphrase=PASS)
        self.assertTrue(any(
            "data folder missing" in item
            for item in report["memories_unreadable"]))

    def test_portability_manifest_lies_and_empty_refuse(self):
        cases = [
            ({}, None),
            ({"settings.json": b'{"x": 1}',
              "milestones.jsonl": b""},
             {"settings_keys": ["nope"]}),
            ({"settings.json": b'{"x": 1}',
              "milestones.jsonl": b""},
             {"memory_files": ["memories/ghost.md"]}),
            ({"settings.json": b'{"x": 1}',
              "milestones.jsonl": b""},
             {"milestone_lines": 99}),
            ({"settings.json": b'{"x": 1}',
              "milestones.jsonl": b""},
             {"exported_at": "2099-01-01T00:00:00Z"}),
            ({"settings.json": b'{"x": 1}',
              "assistant.db": b"junk",
              "milestones.jsonl": b""}, None),
        ]
        for index, (entries, extra) in enumerate(cases):
            bundle = craft(
                os.path.join(self.root, "lie%d.bak" % index),
                entries, extra)
            check = P.verify_bundle(bundle, passphrase=PASS)
            self.assertFalse(check["ok"], (entries, extra))
            self.assertTrue(check["failed"], (entries, extra))

    def test_windows_unsafe_entry_names_refuse(self):
        for index, name in enumerate([
                "memories/..\\evil.md",
                "memories/a.md:hidden",
                "memories/CON.md",
                "memories/trailing.md "]):
            bundle = craft(
                os.path.join(self.root, "unsafe%d.bak" % index),
                {"settings.json": b"{}",
                 name: b"pwned",
                 "milestones.jsonl": b""})
            self.assertFalse(P.verify_bundle(
                bundle, passphrase=PASS)["ok"], name)
            self.assertFalse(B.verify_bundle(
                bundle, passphrase=PASS)["ok"], name)
            target = os.path.join(self.root, "utarget%d" % index)
            os.makedirs(target)
            report = P.import_bundle(
                bundle, target, passphrase=PASS)
            self.assertTrue(report["failed"], name)
            self.assertEqual(os.listdir(target), [], name)

    def test_portability_import_conflict_applies_nothing(self):
        bundle = craft(
            os.path.join(self.root, "conflict.bak"),
            {"settings.json": b'{"x": 1}',
             "memories/a.md": b"new a",
             "memories/b.md": b"new b",
             "milestones.jsonl": b'{"event": "e"}\n'})
        target = os.path.join(self.root, "ctarget")
        os.makedirs(os.path.join(target, "memories", "a.md"))
        with open(os.path.join(
                target, "memories", "b.md"), "w") as fh:
            fh.write("old b")
        with open(os.path.join(
                target, "milestones.jsonl"), "w") as fh:
            fh.write("old milestones")
        report = P.import_bundle(bundle, target, passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertEqual(report["applied"], [])
        self.assertIsNone(report["settings"])
        with open(os.path.join(
                target, "memories", "b.md")) as fh:
            self.assertEqual(fh.read(), "old b")
        with open(os.path.join(
                target, "milestones.jsonl")) as fh:
            self.assertEqual(fh.read(), "old milestones")

    def test_export_destination_and_passphrase_guards(self):
        data = self.data()
        with open(os.path.join(data, "milestones.jsonl"), "w") as fh:
            fh.write('{"event": "e"}\n')
        for dest in (
                os.path.join(data, "memories", "evil.md"),
                os.path.join(data, "milestones.jsonl")):
            with self.assertRaises(ValueError):
                P.export_bundle(
                    data, {"x": 1}, dest, passphrase=PASS)
        with open(os.path.join(data, "milestones.jsonl")) as fh:
            self.assertEqual(fh.read(), '{"event": "e"}\n')
        for passphrase in ("   ", 123, None):
            with self.assertRaises(ValueError):
                P.export_bundle(
                    data, {"x": 1},
                    os.path.join(self.root, "ws.bak"),
                    passphrase=passphrase)
            with self.assertRaises(ValueError):
                B.create_backup(
                    data, {"x": 1},
                    os.path.join(self.root, "wsb.bak"),
                    passphrase=passphrase)
        victim = os.path.join(self.root, "victim.bak")
        with open(victim, "w") as fh:
            fh.write("old")
        report = P.export_bundle(
            data, {"x": 1}, victim, passphrase=PASS)
        self.assertTrue(report["replaced_existing"])

    def test_settings_shapes_refuse_plainly(self):
        data = self.data()
        deep = {}
        cursor = deep
        for _ in range(2000):
            cursor["a"] = {}
            cursor = cursor["a"]
        for settings in (
                {"x": float("inf")}, {1: "x"}, deep, ["x"]):
            with self.assertRaises(ValueError, msg=repr(settings)[:60]):
                B.create_backup(
                    data, settings,
                    os.path.join(self.root, "shape.bak"),
                    passphrase=PASS)
            with self.assertRaises(ValueError, msg=repr(settings)[:60]):
                P.export_bundle(
                    data, settings,
                    os.path.join(self.root, "shapep.bak"),
                    passphrase=PASS)

    def test_milestones_invalid_utf8_counted_not_altered(self):
        data = self.data()
        with open(os.path.join(data, "milestones.jsonl"), "wb") as fh:
            fh.write(b'{"event": "caf\xff"}\n{"event": "ok"}\n')
        report = B.create_backup(
            data, {"x": 1}, os.path.join(self.root, "ms.bak"),
            passphrase=PASS)
        self.assertEqual(report["milestone_lines"], 1)
        self.assertEqual(report["milestones_skipped_malformed"], 1)

    def test_consent_choices_do_not_travel_in_bundle(self):
        class Config:
            voice_name = "test"
            private_mode = True
            feedback_reporting_enabled = True

        collected = collect_portability_settings(
            Config(),
            qsettings_get=lambda key, default=None: True)
        self.assertNotIn("PRIVATE_MODE", collected)
        self.assertNotIn("FEEDBACK_REPORTING_ENABLED", collected)
        self.assertNotIn("telemetry/enabled", collected)
        saved = {}
        applied = apply_portability_settings(
            {"PRIVATE_MODE": "false",
             "FEEDBACK_REPORTING_ENABLED": "true",
             "telemetry/enabled": True},
            config_save_fn=lambda k, v: saved.__setitem__(k, v),
            qsettings_set=lambda k, v: saved.__setitem__(k, v))
        self.assertEqual(applied["applied"], [])
        self.assertEqual(len(applied["skipped"]), 3)
        self.assertEqual(saved, {})

    def test_settings_file_shapes(self):
        planned, skipped = S.plan_import(
            {"pulse/refresh_ms": "999999"})
        self.assertEqual(planned["pulse/refresh_ms"], 60000)
        self.assertEqual(skipped["clamped"], ["pulse/refresh_ms"])
        planned, skipped = S.plan_import(
            {"pulse/refresh_ms": "9" * 5000})
        self.assertEqual(planned["pulse/refresh_ms"], 60000)
        self.assertEqual(skipped["clamped"], ["pulse/refresh_ms"])
        planned, skipped = S.plan_import(
            {"pulse/refresh_ms": 10 ** 5000})
        self.assertEqual(planned["pulse/refresh_ms"], 60000)
        self.assertEqual(skipped["clamped"], ["pulse/refresh_ms"])
        incoming = S.parse_import_payload(
            b'\xef\xbb\xbf{"app": "VYUK", "settings": {}}', "1.0")
        self.assertEqual(incoming, {})
        incoming = S.parse_import_payload(
            b'{"app": "VYUK", "settings": '
            b'{"theme_pack/tokens": "{\\"a\\": 1, \\"a\\": 2}"}}',
            "1.0")
        self.assertIn("theme_pack/tokens", incoming)
        with self.assertRaises(ValueError):
            S.parse_import_payload(
                b'{"app": "VYUK", "settings": '
                b'{"theme": "a", "theme": "b"}}', "1.0")
        with self.assertRaises(ValueError) as ctx:
            S.parse_import_payload(
                json.dumps({
                    "app": "VYUK", "version": "9" * 5000,
                    "settings": {}}).encode(), "1.0")
        self.assertIn("newer VYUK", str(ctx.exception))

    def test_import_changes_unknown_key_plain(self):
        class Store:
            def allKeys(self):
                return []

            def value(self, key):
                return None

        with self.assertRaises(ValueError):
            S.import_changes(Store(), {"unknown/key": 1})


if __name__ == "__main__":
    unittest.main()
