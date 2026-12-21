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


def craft(path, entries, manifest_extra=None):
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
    if manifest_extra:
        manifest.update(manifest_extra)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        for name, blob in entries.items():
            zf.writestr(name, blob)
        zf.writestr("manifest.json", json.dumps(manifest))
    with open(path, "wb") as fh:
        fh.write(encrypt_backup_blob(inner.getvalue(), PASS))
    return path


class Store:
    def __init__(self, sync_result=True, status=None):
        self.v = {}
        self.sync_result = sync_result
        self.status_value = status

    def allKeys(self):
        return list(self.v)

    def value(self, key):
        return self.v[key]

    def setValue(self, key, value):
        self.v[key] = value

    def remove(self, key):
        self.v.pop(key, None)

    def sync(self):
        return self.sync_result

    def status(self):
        return self.status_value


class Round55ExportImportDeep5(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.data = os.path.join(self.root, "data")
        os.makedirs(os.path.join(self.data, "memories"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_case_variant_and_dynamic_consent_never_travels(self):
        for settings in (
                {"Telemetry/Enabled": True},
                {"TELEMETRY/ENABLED": True},
                {" telemetry/enabled": True},
                {"telemetry\\enabled": True},
                {"Watchers/Clipboard": True},
                {"suggestions/Auto_Act": True},
                {"suggestions/auto_act_email": True},
                {"coach_marks/other_shown": True},
                {"firstrun/other_state": "done"},
                {"ONBOARDED": True},
                {"setup/Brain_Choice": "cloud"}):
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
            {"settings.json": b'{"Telemetry/Enabled": true}',
             "milestones.jsonl": b""})
        self.assertFalse(
            P.verify_bundle(bundle, passphrase=PASS)["ok"])
        report = P.export_bundle(
            self.data,
            {"watchers/enabled": True, "memory/view": "list",
             "suggestions/enabled": True, "theme": "Cyan"},
            os.path.join(self.root, "ok.vyuk"), passphrase=PASS)
        self.assertEqual(report["settings_keys"], 4)
        self.assertTrue(P.verify_bundle(
            os.path.join(self.root, "ok.vyuk"),
            passphrase=PASS)["ok"])

    def test_blank_data_and_target_never_use_working_folder(self):
        with open(os.path.join(
                self.data, "memories", "leak.md"), "w") as fh:
            fh.write("cwd memory")
        cwd = os.getcwd()
        os.chdir(self.data)
        try:
            for bad in ("", "   ", None, 123):
                with self.assertRaises(ValueError, msg=repr(bad)):
                    P.export_bundle(
                        bad, {"theme": "Cyan"},
                        os.path.join(self.root, "b.vyuk"),
                        passphrase=PASS)
            with self.assertRaises(ValueError):
                P.export_bundle(
                    self.data, {"theme": "Cyan"}, "",
                    passphrase=PASS)
        finally:
            os.chdir(cwd)
        bundle = craft(
            os.path.join(self.root, "ok.vyuk"),
            {"settings.json": b'{"theme": "Cyan"}',
             "memories/a.md": b"hi",
             "milestones.jsonl": b'{"event": "x"}\n'})
        target = os.path.join(self.root, "target")
        os.makedirs(target)
        os.chdir(target)
        try:
            for bad in ("", "   ", None, 123):
                report = P.import_bundle(
                    bundle, bad, passphrase=PASS)
                self.assertTrue(report["failed"], repr(bad))
                self.assertIsNone(report["settings"])
            self.assertFalse(os.path.exists(
                os.path.join(target, "memories")))
            self.assertFalse(os.path.exists(
                os.path.join(target, "milestones.jsonl")))
        finally:
            os.chdir(cwd)

    def test_export_metadata_cannot_smuggle_secrets(self):
        path = os.path.join(self.root, "s.json")
        for payload in (
                {"app": "VYUK",
                 "version": {"api_key": "sk-live-1234567890"},
                 "settings": {"theme": "Cyan"}},
                {"app": "VYUK",
                 "exported_at": {"token": "abc"},
                 "settings": {"theme": "Cyan"}},
                {"app": "VYUK", "version": "1\u202eevil",
                 "settings": {"theme": "Cyan"}},
                {"app": "VYUK", "exported_at": "x" * 500,
                 "settings": {"theme": "Cyan"}},
                {"app": "VYUK", "version": True,
                 "settings": {"theme": "Cyan"}}):
            with self.assertRaises(ValueError, msg=repr(payload)):
                S.write_export_file(path, payload)
            self.assertFalse(os.path.exists(path))
        S.write_export_file(path, {
            "app": "VYUK", "version": "1.0.0",
            "exported_at": "2026-01-01T00:00:00",
            "settings": {"theme": "Cyan"}})
        self.assertTrue(os.path.exists(path))
        with self.assertRaises(ValueError):
            S.write_export_file("", {
                "app": "VYUK", "settings": {"theme": "Cyan"}})
        raw = json.dumps({
            "app": "VYUK", "version": "9\u202e9",
            "settings": {"theme": "Cyan"}}).encode()
        with self.assertRaises(ValueError) as caught:
            S.parse_import_payload(raw, "1.0.0")
        self.assertNotIn("\u202e", str(caught.exception))
        raw = json.dumps({
            "app": "VYUK", "exported_at": "x" * 500,
            "settings": {"theme": "Cyan"}}).encode()
        with self.assertRaises(ValueError):
            S.parse_import_payload(raw, "1.0.0")

    def test_hidden_characters_and_key_shapes_refused(self):
        for settings in (
                {"theme": "Cyan\u200b"},
                {"theme": "Cyan\ufeff"},
                {"theme": "Cyan\ud800"},
                {"theme": "Cyan\u206a"},
                {"theme": "Cyan\U000e0041"},
                {"": "x"},
                {"a\nb": "x"},
                {"a\u202eb": "x"},
                {"theme": "Cyan", "THEME": "Red"}):
            store = {}
            with self.assertRaises(ValueError, msg=repr(settings)):
                P.apply_settings(settings, store)
            self.assertEqual(store, {})
            with self.assertRaises(ValueError, msg=repr(settings)):
                P.export_bundle(
                    self.data, settings,
                    os.path.join(self.root, "h.vyuk"),
                    passphrase=PASS)
        planned, skipped = S.plan_import({"home/city": "Pune\u200b"})
        self.assertEqual(planned, {})
        self.assertEqual(skipped["invalid"], ["home/city"])
        planned, skipped = S.plan_import(
            {"home/city": "Pune\u200d"})
        self.assertEqual(planned, {"home/city": "Pune\u200d"})

    def test_respelled_secret_keys_refuse_everywhere(self):
        for key in ("pass_phrase", "seedphrase", "secretkey",
                    "bearertoken", "sessiontoken", "recovery_code",
                    "backup_code", "masterkey", "keyfile",
                    "certfile", "webhookurl", "cookiejar",
                    "authenticator", "credentialstore",
                    "tokenvalue", "2fa_code"):
            self.assertTrue(S.secret_shaped_key(key), key)
            store = {}
            with self.assertRaises(ValueError, msg=key):
                P.apply_settings({key: "x"}, store)
            self.assertEqual(store, {})
            planned, skipped = S.plan_import({key: "x"})
            self.assertEqual(planned, {}, key)
            self.assertEqual(skipped["secret"], [key], key)
        for key in ("monkey", "keyboard", "author", "token_budget"):
            self.assertFalse(S.secret_shaped_key(key), key)

    def test_numeric_strings_are_ascii_only(self):
        for value in ("1_0", "١.٥", "0x10", "1,5", "nan", "inf"):
            ok, _value = S._coerce("sounds_volume", value)
            self.assertFalse(ok, value)
        self.assertEqual(
            S._coerce("sounds_volume", "0.5"), (True, 0.5))
        self.assertEqual(
            S._coerce("sounds_volume", "5e-1"), (True, 0.5))
        for value in ("١٢٣", "1_000"):
            ok, _value = S._coerce("pulse/refresh_ms", value)
            self.assertFalse(ok, value)
        self.assertEqual(
            S._coerce("pulse/refresh_ms", "500"), (True, 500))

    def test_apply_settings_sync_status_and_copies(self):
        for store in (Store("false"), Store(0),
                      Store(True, status="AccessError")):
            with self.assertRaises(RuntimeError):
                P.apply_settings({"theme": "Cyan"}, store)
            self.assertEqual(store.v, {})
        store = Store(None)
        self.assertEqual(
            P.apply_settings({"theme": "Cyan"}, store), ["theme"])
        source = {"skills/pinned": ["a"]}
        plain = {}
        P.apply_settings(source, plain)
        source["skills/pinned"].append("b")
        self.assertEqual(plain, {"skills/pinned": ["a"]})

    def test_manifest_extra_and_milestone_shapes_refused(self):
        bundle = craft(
            os.path.join(self.root, "x.vyuk"),
            {"settings.json": b'{"theme": "Cyan"}',
             "milestones.jsonl": b""},
            {"api_key": "sk-live-1234567890"})
        check = P.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertTrue(any(
            "manifest carries" in item for item in check["failed"]))
        for lines in (b'{"event": "a", "event": "b"}\n',
                      b'{"event": 123}\n',
                      b'{"event": ""}\n',
                      b'{"event": "  "}\n'):
            bundle = craft(
                os.path.join(self.root, "m.vyuk"),
                {"settings.json": b'{"theme": "Cyan"}',
                 "milestones.jsonl": lines})
            self.assertFalse(P.verify_bundle(
                bundle, passphrase=PASS)["ok"], lines)
        bundle = craft(
            os.path.join(self.root, "ok.vyuk"),
            {"settings.json": b'{"theme": "Cyan"}',
             "milestones.jsonl": b'{"event": "started"}\n'})
        self.assertTrue(
            P.verify_bundle(bundle, passphrase=PASS)["ok"])

    def test_hidden_memory_names_named_not_restored(self):
        bundle = craft(
            os.path.join(self.root, "n.vyuk"),
            {"settings.json": b'{"theme": "Cyan"}',
             "memories/a\u202e.md": b"hi",
             "milestones.jsonl": b""})
        check = P.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertTrue(any(
            "hidden" in item for item in check["failed"]))
        target = os.path.join(self.root, "target")
        os.makedirs(target)
        report = P.import_bundle(bundle, target, passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertFalse(os.path.exists(
            os.path.join(target, "memories")))
        with open(os.path.join(
                self.data, "memories", "b\u200b.md"), "w") as fh:
            fh.write("hidden name")
        with open(os.path.join(
                self.data, "memories", "good.md"), "w") as fh:
            fh.write("good")
        report = P.export_bundle(
            self.data, {"theme": "Cyan"},
            os.path.join(self.root, "e.vyuk"), passphrase=PASS)
        self.assertEqual(report["memory_files"], 1)
        self.assertTrue(any(
            "hidden" in item
            for item in report["memories_unreadable"]))
        self.assertTrue(P.verify_bundle(
            os.path.join(self.root, "e.vyuk"),
            passphrase=PASS)["ok"])


if __name__ == "__main__":
    unittest.main()
