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

PASS = "correct horse battery"
SECRET_VALUE = "sk-proj-abcdefghijklmnopqrstuvwxyz0123456789"


def craft(path, entries, manifest_blob=None):
    if manifest_blob is None:
        manifest = {
            "format": "vyuk-portability-1",
            "exported_at": "2026-01-01T00:00:00Z",
            "hashes": {k: hashlib.sha256(v).hexdigest()
                       for k, v in entries.items()},
        }
        manifest_blob = json.dumps(manifest).encode("utf-8")
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("manifest.json", manifest_blob)
        for name, blob in entries.items():
            zf.writestr(name, blob)
    with open(path, "wb") as fh:
        fh.write(B.encrypt_backup_blob(inner.getvalue(), PASS))
    return path


class FakeStore:
    def __init__(self, data=None, fail_key=None):
        self.d = dict(data or {})
        self.fail_key = fail_key

    def allKeys(self):
        return list(self.d)

    def value(self, key):
        if key == self.fail_key:
            raise RuntimeError("corrupt entry")
        return self.d.get(key)

    def setValue(self, key, value):
        self.d[key] = value

    def remove(self, key):
        self.d.pop(key, None)

    def sync(self):
        return True


class ExportImportDeep3(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name
        self.data = os.path.join(self.root, "data")
        os.makedirs(os.path.join(self.data, "memories"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_respelled_secret_keys_refuse_everywhere(self):
        keys = [
            "passwd", "session_id", "sessionId", "cookie",
            "authorization", "authToken", "privateKey", "jwt",
            "totp", "passcode", "pwd", "mnemonic", "dsn",
            "certificate", "keystore",
        ]
        for key in keys:
            self.assertTrue(S.secret_shaped_key(key), key)
            self.assertTrue(B._secret_shaped_setting_key(key), key)
            with self.assertRaises(ValueError, msg=key):
                P.export_bundle(
                    self.data, {key: "x"},
                    os.path.join(self.root, "k.bak"),
                    passphrase=PASS)
        self.assertFalse(S.secret_shaped_key("token_budget"))
        self.assertFalse(B._secret_shaped_setting_key("token_budget"))

    def test_secret_shaped_values_never_travel(self):
        store = FakeStore({
            "theme": "Cyan",
            "home/city": SECRET_VALUE,
            "skills/pinned": ["notes", SECRET_VALUE],
            "theme_pack/tokens": '{"api_key": "sk-live-value"}',
        })
        out, skipped = S.exportable_settings(store)
        self.assertEqual(out, {"theme": "Cyan"})
        self.assertEqual(
            sorted(skipped["secret"]),
            ["home/city", "skills/pinned", "theme_pack/tokens"])
        planned, skipped = S.plan_import({
            "theme": "Cyan",
            "home/city": "https://user:pass@example.com",
            "doctor/run_selection": "Bearer abcdefghijklmnopqrstuv",
        })
        self.assertEqual(planned, {"theme": "Cyan"})
        self.assertEqual(
            sorted(skipped["secret"]),
            ["doctor/run_selection", "home/city"])
        with self.assertRaises(ValueError):
            S.apply_import(
                FakeStore(), {"home/city": SECRET_VALUE})
        with self.assertRaises(ValueError):
            P.export_bundle(
                self.data, {"home_city": SECRET_VALUE},
                os.path.join(self.root, "v.bak"), passphrase=PASS)
        bundle = craft(
            os.path.join(self.root, "plant.bak"),
            {"settings.json": json.dumps(
                {"home_city": SECRET_VALUE}).encode("utf-8"),
             "milestones.jsonl": b""})
        self.assertFalse(P.verify_bundle(
            bundle, passphrase=PASS)["ok"])
        store = {}
        with self.assertRaises(ValueError):
            P.apply_settings({"home_city": SECRET_VALUE}, store)
        self.assertEqual(store, {})

    def test_consent_does_not_travel_in_bundle_chain(self):
        consent = {
            "telemetry/enabled": True,
            "suggestions/auto_act": True,
            "watchers/clipboard": True,
            "onboarded": True,
            "firstrun/stage/permissions": "done",
            "PRIVATE_MODE": "true",
            "FEEDBACK_REPORTING_ENABLED": "true",
        }
        for key, value in consent.items():
            with self.assertRaises(ValueError, msg=key):
                P.export_bundle(
                    self.data, {key: value},
                    os.path.join(self.root, "c.bak"),
                    passphrase=PASS)
            store = {}
            with self.assertRaises(ValueError, msg=key):
                P.apply_settings({key: value}, store)
            self.assertEqual(store, {})
        bundle = craft(
            os.path.join(self.root, "consent.bak"),
            {"settings.json": b'{"telemetry/enabled": true}',
             "milestones.jsonl": b""})
        check = P.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        target = os.path.join(self.root, "target")
        os.makedirs(target)
        report = P.import_bundle(bundle, target, passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertIsNone(report["settings"])
        report = P.export_bundle(
            self.data,
            {"watchers/enabled": True, "memory/view": "list",
             "theme": "Cyan"},
            os.path.join(self.root, "ok.bak"), passphrase=PASS)
        self.assertEqual(report["settings_keys"], 3)
        self.assertTrue(P.verify_bundle(
            os.path.join(self.root, "ok.bak"),
            passphrase=PASS)["ok"])

    def test_duplicate_and_deep_bundle_json_fail_plainly(self):
        bundle = craft(
            os.path.join(self.root, "dup.bak"),
            {"settings.json": b'{"theme": "Rose", "theme": "Blue"}',
             "milestones.jsonl": b""})
        check = P.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertTrue(any(
            "more than once" in item for item in check["failed"]))
        entries = {"settings.json": b'{"theme": "Cyan"}',
                   "milestones.jsonl": b""}
        hashes = {k: hashlib.sha256(v).hexdigest()
                  for k, v in entries.items()}
        manifest_blob = (
            '{"format": "vyuk-portability-1",'
            ' "format": "vyuk-portability-1", "hashes": '
            + json.dumps(hashes) + "}").encode("utf-8")
        bundle = craft(
            os.path.join(self.root, "dupm.bak"), entries,
            manifest_blob=manifest_blob)
        self.assertFalse(P.verify_bundle(
            bundle, passphrase=PASS)["ok"])
        deep = b'{"a":' * 20000 + b"1" + b"}" * 20000
        bundle = craft(
            os.path.join(self.root, "deep.bak"),
            {"settings.json": deep, "milestones.jsonl": b""})
        check = P.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        target = os.path.join(self.root, "target2")
        os.makedirs(target)
        report = P.import_bundle(bundle, target, passphrase=PASS)
        self.assertTrue(report["failed"])

    def test_settings_file_version_and_duplicates_plain(self):
        for payload in (
                {"app": "VYUK", "version": [99], "settings": {}},
                {"app": "VYUK", "version": "x99", "settings": {}},
                {"app": "VYUK", "version": "-99", "settings": {}},
                {"app": "VYUK", "version": True, "settings": {}}):
            with self.assertRaises(ValueError, msg=repr(payload)):
                S.parse_import_payload(
                    json.dumps(payload).encode("utf-8"), "1.0.0")
        with self.assertRaises(ValueError):
            S.parse_import_payload(
                b'{"app": "VYUK", "settings":'
                b' {"theme_pack/tokens": {"a": 1, "a": 2}}}',
                "1.0.0")
        incoming = S.parse_import_payload(
            b'{"app": "VYUK", "settings": {"theme": "Rose"}}',
            "1.0.0")
        self.assertEqual(incoming, {"theme": "Rose"})

    def test_corrupt_store_reads_held_not_crash(self):
        store = FakeStore(
            {"theme": "Cyan", "home/city": "Pune"},
            fail_key="home/city")
        out, skipped = S.exportable_settings(store)
        self.assertEqual(out, {"theme": "Cyan"})
        self.assertEqual(skipped["unexportable"], ["home/city"])
        changed, unchanged = S.import_changes(
            FakeStore({"theme": "Rose"}, fail_key="theme"),
            {"theme": "Cyan"})
        self.assertEqual(changed, ["theme"])
        self.assertEqual(unchanged, [])

    def test_bidi_and_control_strings_invalid(self):
        for value in ("Pune\u202eevil", "Pune\x7f", "Pune\x85",
                      "Pune\u2066x"):
            planned, skipped = S.plan_import({"home/city": value})
            self.assertEqual(planned, {}, repr(value))
            self.assertEqual(skipped["invalid"], ["home/city"])
        planned, skipped = S.plan_import(
            {"skills/pinned": ["notes\u202e"]})
        self.assertEqual(planned, {})
        self.assertEqual(skipped["invalid"], ["skills/pinned"])
        planned, _skipped = S.plan_import({"home/city": "Pune"})
        self.assertEqual(planned, {"home/city": "Pune"})

    def test_write_export_file_refuses_held_entries(self):
        path = os.path.join(self.root, "settings.json")
        for settings in (
                {"api_key": "sk-x"},
                {"telemetry/enabled": True},
                {"home/city": SECRET_VALUE},
                {"chat/composer_draft": "draft"}):
            with self.assertRaises(ValueError, msg=repr(settings)):
                S.write_export_file(
                    path, {"app": "VYUK", "settings": settings})
            self.assertFalse(os.path.exists(path))
        with self.assertRaises(ValueError):
            S.write_export_file(
                self.root, {"app": "VYUK", "settings": {}})
        S.write_export_file(
            path, {"app": "VYUK", "settings": {"theme": "Cyan"}})
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(
                json.load(fh)["settings"], {"theme": "Cyan"})

    def test_round_trip_still_exact(self):
        original = {
            "theme": "Violet",
            "home/city": "Pune",
            "skills/pinned": ["notes", "music"],
            "theme_pack/tokens": '{"bg": "#101018"}',
            "presence/briefing_time": "07:30",
        }
        exported, skipped = S.exportable_settings(
            FakeStore(original))
        self.assertEqual(exported, original)
        self.assertEqual(sum(len(v) for v in skipped.values()), 0)
        planned, skipped = S.plan_import(exported)
        self.assertEqual(planned, original)
        self.assertEqual(sum(len(v) for v in skipped.values()), 0)


if __name__ == "__main__":
    unittest.main()
