import hashlib
import io
import json
import os
import tempfile
import unittest
import zipfile

from core import backup as B
from core import portability as P
from core.creative_dev_social_t2 import export_vcards, import_vcards

PASS = "correct horse battery"


def craft(path, entries, manifest_extra=None, fmt="vyuk-backup-v2"):
    manifest = {
        "format": fmt,
        "created_at": "2026-01-01T00:00:00Z",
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


class ExportImportDeep(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def data(self, name="data"):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.join(path, "memories"))
        with open(os.path.join(path, "memories", "a.md"), "w") as fh:
            fh.write("# a\n")
        return path

    def test_memories_symlink_not_followed_or_collected(self):
        outside = os.path.join(self.root, "outside")
        os.makedirs(outside)
        with open(os.path.join(outside, "secret.md"), "w") as fh:
            fh.write("outside\n")
        data = os.path.join(self.root, "linked")
        os.makedirs(data)
        os.symlink(outside, os.path.join(data, "memories"))
        out = os.path.join(self.root, "linked.vyukbak")
        report = B.create_backup(data, {"x": 1}, out, passphrase=PASS)
        self.assertEqual(report["memory_files"], 0)
        self.assertTrue(any("link" in item for item in
                            report["memories_unreadable"]))
        report = P.export_bundle(
            data, {"x": 1}, os.path.join(self.root, "p.vyukbak"),
            passphrase=PASS)
        self.assertEqual(report["memory_files"], 0)
        self.assertTrue(report["memories_unreadable"])

    def test_non_memory_files_named_and_upper_md_collected(self):
        data = self.data()
        for name in ("notes.txt", "index.json"):
            with open(os.path.join(data, "memories", name), "w") as fh:
                fh.write("x")
        with open(os.path.join(data, "memories", "UPPER.MD"), "w") as fh:
            fh.write("# upper\n")
        out = os.path.join(self.root, "b.vyukbak")
        report = B.create_backup(data, {"x": 1}, out, passphrase=PASS)
        self.assertEqual(report["memory_files"], 2)
        self.assertEqual(sorted(report["memories_skipped"]),
                         ["index.json", "notes.txt"])
        B.set_backup_passphrase(data, PASS)
        exported = B.export_my_data(
            os.path.join(self.root, "e.vyukbak"), data_dir=data)
        self.assertIn("notes.txt", exported["sentence"])
        self.assertIn("Left out", exported["sentence"])

    def test_memories_as_file_named_not_silent(self):
        data = os.path.join(self.root, "filemem")
        os.makedirs(data)
        with open(os.path.join(data, "memories"), "w") as fh:
            fh.write("x")
        report = B.create_backup(
            data, {"x": 1}, os.path.join(self.root, "f.vyukbak"),
            passphrase=PASS)
        self.assertEqual(report["memory_files"], 0)
        self.assertTrue(report["memories_unreadable"])

    def test_assistant_db_and_milestones_shapes_named(self):
        data = self.data()
        os.makedirs(os.path.join(data, "assistant.db"))
        os.symlink(os.path.join(self.root, "nowhere"),
                   os.path.join(data, "milestones.jsonl"))
        report = B.create_backup(
            data, {"x": 1}, os.path.join(self.root, "g.vyukbak"),
            passphrase=PASS)
        self.assertIsNone(report["assistant_db"])
        self.assertIn("not a file", report["assistant_db_error"])
        self.assertIn("link", report["milestones_error"])

    def test_export_overwrite_and_suffix_disclosed(self):
        data = self.data()
        B.set_backup_passphrase(data, PASS)
        victim = os.path.join(self.root, "report.docx")
        with open(victim, "w") as fh:
            fh.write("important")
        report = B.export_my_data(victim, data_dir=data)
        self.assertTrue(report["replaced_existing"])
        self.assertIn("replaced the file", report["sentence"])
        self.assertIn("encrypted VYUK bundle", report["sentence"])

    def test_manifest_lying_counts_refuse(self):
        entries = {"settings.json": b'{"x": 1}',
                   "milestones.jsonl": b'{"event": "a"}\n'}
        cases = [
            {"settings_keys": ["nope"]},
            {"milestone_lines": 999},
            {"milestones_skipped_malformed": "lots"},
            {"transcripts_stripped": -5},
            {"created_at": "2099-01-01T00:00:00Z"},
        ]
        for index, extra in enumerate(cases):
            bundle = craft(
                os.path.join(self.root, "lie%d.vyukbak" % index),
                entries, extra)
            check = B.verify_bundle(bundle, passphrase=PASS)
            self.assertFalse(check["ok"], extra)
            self.assertTrue(check["failed"], extra)

    def test_case_colliding_entries_refuse(self):
        entries = {"settings.json": b'{"x": 1}',
                   "memories/A.md": b"upper",
                   "memories/a.md": b"lower"}
        bundle = craft(os.path.join(self.root, "case.vyukbak"), entries)
        check = B.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertIn("letter case", check["failed"][0])
        target = os.path.join(self.root, "target")
        os.makedirs(target)
        report = B.restore_bundle(bundle, target, passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertEqual(os.listdir(target), [])

    def test_secret_shaped_settings_keys_refuse(self):
        data = self.data()
        for settings in ({"api_key": "sk-x"}, {"refresh_token": "r"},
                         {"backup_passphrase": "p"}):
            with self.assertRaises(ValueError):
                B.create_backup(
                    data, settings,
                    os.path.join(self.root, "s.vyukbak"),
                    passphrase=PASS)
            with self.assertRaises(ValueError):
                P.export_bundle(
                    data, settings,
                    os.path.join(self.root, "sp.vyukbak"),
                    passphrase=PASS)
        report = B.create_backup(
            data, {"token_budget": 5, "theme": "dark"},
            os.path.join(self.root, "ok.vyukbak"), passphrase=PASS)
        self.assertEqual(report["settings_keys"], 2)

    def test_whitespace_passphrase_refused_and_corrupt_named(self):
        data = self.data()
        with self.assertRaises(ValueError):
            B.set_backup_passphrase(data, "   ")
        B.set_backup_passphrase(data, PASS)
        with open(os.path.join(data, B.PASSPHRASE_FILENAME),
                  "wb") as fh:
            fh.write(b"garbage")
        self.assertTrue(B.backup_passphrase_unreadable(data))
        with self.assertRaises(ValueError) as ctx:
            B.export_my_data(data_dir=data)
        self.assertIn("could not be read", str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            B.import_my_data(data_dir=data)
        self.assertIn("could not be read", str(ctx.exception))

    def test_oversize_bundle_file_refused_before_read(self):
        bundle = os.path.join(self.root, "huge.vyukbak")
        with open(bundle, "wb") as fh:
            fh.truncate(B._MAX_BUNDLE_FILE_BYTES + 1)
        check = B.verify_bundle(bundle, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertIn("bundle-too-large", check["failed"][0])

    def test_portability_format_and_symlink_escape(self):
        entries = {"settings.json": b'{"x": 1}',
                   "memories/sub/evil.md": b"pwned\n",
                   "milestones.jsonl": b""}
        bundle = craft(os.path.join(self.root, "esc.vyukbak"), entries,
                       fmt="vyuk-portability-1")
        target = os.path.join(self.root, "ptarget")
        outside = os.path.join(self.root, "poutside")
        os.makedirs(os.path.join(target, "memories"))
        os.makedirs(outside)
        os.symlink(outside, os.path.join(target, "memories", "sub"))
        report = P.import_bundle(bundle, target, passphrase=PASS)
        self.assertTrue(report["failed"])
        self.assertEqual(os.listdir(outside), [])
        foreign = craft(os.path.join(self.root, "foreign.vyukbak"),
                        entries, fmt="someone-elses-format")
        check = P.verify_bundle(foreign, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertTrue(any("format-mismatch" in item
                            for item in check["failed"]))

    def test_vcard_export_carries_import_fields(self):
        contacts = [{
            "name": "Priya Nair",
            "phones": ["+91 98100 00000"],
            "emails": ["priya@example.com"],
            "birthday": "1990-04-12",
            "address": "12 Rose Street, Pune; 411001",
            "url": "https://example.com/priya",
            "nickname": "Pri",
            "relationship": "friend",
            "pinned": True,
        }]
        out = os.path.join(self.root, "contacts.vcf")
        with open(out, "w") as fh:
            fh.write("old")
        result = export_vcards(json.dumps(contacts), out)
        self.assertTrue(result["replaced_existing"])
        self.assertEqual(result["not_carried"],
                         ["pinned", "relationship"])
        with open(out) as fh:
            back = import_vcards(fh.read())["people"][0]
        self.assertEqual(back["birthday"], "1990-04-12")
        self.assertEqual(back["address"],
                         "12 Rose Street, Pune; 411001")
        self.assertEqual(back["url"], "https://example.com/priya")
        self.assertEqual(back["nickname"], "Pri")

    def test_vcard_birthday_difference_not_deduped(self):
        base = {"name": "Sam Rao", "phones": ["9810000000"]}
        contacts = [dict(base, birthday="1990-01-01"),
                    dict(base, birthday="1991-01-01")]
        out = os.path.join(self.root, "sams.vcf")
        result = export_vcards(json.dumps(contacts), out)
        self.assertEqual(result["cards"], 2)
        self.assertNotIn("duplicates_skipped", result)


if __name__ == "__main__":
    unittest.main()
