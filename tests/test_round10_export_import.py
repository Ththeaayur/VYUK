import hashlib
import io
import json
import os
import pathlib
import re
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from core import backup as B
from core import portability as P
from core.version import VERSION

PASS = "round10-passphrase"
SENTINELS = {
    "google_token.json": "SENTINEL-GOOGLE-TOKEN-aa11",
    "gemini_token.json": "SENTINEL-GEMINI-TOKEN-bb22",
    "voice_pin.bin": "SENTINEL-VOICE-PIN-cc33",
    "skill_trust_store.json": "SENTINEL-SKILL-TRUST-dd44",
    "user_trusted_plugins.json": "SENTINEL-PLUGIN-TRUST-ee55",
    "mcp_servers.json": "SENTINEL-MCP-SECRET-ff66",
    "secrets.json": "SENTINEL-SECRETS-0011",
    "credentials.json": "SENTINEL-CREDENTIALS-2233",
}
USER_STORES = (
    "playbooks.json", "routines.json", "timeline.jsonl",
    "watches.json", "senses_timeline.jsonl", "disk_index_roots.json",
    "permission_grants.json", "permission_folders.json",
    "confirm_allowlist.json", "confirm_allowlist_paused.json",
    "always_allow_events.jsonl", "browser_site_grants.json",
    "browser_denylist.json", "vision_exclusions.json",
    "scheduler_reminders.json", "people_graph.json",
    "profiles.json", "snippets.json", "routine_templates.json",
    "anticipation_routines.json",
)
SECRET_SHAPES = (
    re.compile(rb"sk-[A-Za-z0-9]{20,}"),
    re.compile(rb"AIza[A-Za-z0-9_-]{20,}"),
    re.compile(rb"ghp_[A-Za-z0-9]{20,}"),
    re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(rb"ya29\.[A-Za-z0-9_-]{10,}"),
)


def _make_data(root):
    data = os.path.join(root, "data")
    os.makedirs(os.path.join(data, "memories", "sub"))
    with open(os.path.join(data, "memories", "note.md"), "w",
              encoding="utf-8") as fh:
        fh.write("owner likes tea\n")
    with open(os.path.join(data, "memories", "sub", "deep.md"), "w",
              encoding="utf-8") as fh:
        fh.write("deep memory\n")
    with open(os.path.join(data, "milestones.jsonl"), "w",
              encoding="utf-8") as fh:
        fh.write('{"event": "first-run"}\n')
    for name in USER_STORES:
        body = '{"event": "x"}\n' if name.endswith(".jsonl") else (
            '{"store": "%s"}' % name)
        with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
            fh.write(body)
    conn = sqlite3.connect(os.path.join(data, "assistant.db"))
    conn.execute("CREATE TABLE facts (k TEXT, v TEXT)")
    conn.execute("INSERT INTO facts VALUES ('drink', 'tea')")
    conn.execute("CREATE TABLE conversation_logs (body TEXT)")
    conn.execute("INSERT INTO conversation_logs VALUES (?)",
                 ("SENTINEL-TRANSCRIPT-4455",))
    conn.commit()
    conn.close()
    conn = sqlite3.connect(os.path.join(data, "disk_index.sqlite3"))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE idx (v TEXT)")
    conn.execute("INSERT INTO idx VALUES ('indexed-row')")
    conn.commit()
    for name, sentinel in SENTINELS.items():
        with open(os.path.join(data, name), "w", encoding="utf-8") as fh:
            fh.write(json.dumps({"value": sentinel}))
    B.set_backup_passphrase(data, PASS)
    return data, conn


def _entries(bundle, passphrase=PASS):
    inner, error = B._read_bundle_zip(bundle, passphrase)
    assert error is None, error
    with zipfile.ZipFile(io.BytesIO(inner)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _craft(root, entries, manifest_entries=None, manifest_obj=None,
           duplicate=None):
    if manifest_obj is None:
        hashes = {n: hashlib.sha256(b).hexdigest()
                  for n, b in entries.items()
                  if manifest_entries is None or n in manifest_entries}
        manifest_obj = {"format": "vyuk-backup-v2", "hashes": hashes,
                        "created_at": "2026-12-20T00:00:00Z",
                        "milestones_skipped_malformed": 0}
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest_obj))
        for name, blob in entries.items():
            zf.writestr(name, blob)
        if duplicate:
            zf.writestr(duplicate, entries[duplicate])
    path = os.path.join(root, "crafted.vyukbak")
    with open(path, "wb") as fh:
        fh.write(B.encrypt_backup_blob(inner.getvalue(), PASS))
    return path


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data, self._wal_conn = _make_data(self.tmp.name)
        self.addCleanup(self._wal_conn.close)
        self.saved = []
        patcher = mock.patch(
            "core.config.save_env_setting",
            side_effect=lambda k, v, **kw: self.saved.append((k, v)))
        patcher.start()
        self.addCleanup(patcher.stop)


class CompletenessTests(_Base):
    def test_export_holds_every_user_store_and_no_secrets(self):
        rep = B.export_my_data(data_dir=self.data)
        entries = _entries(rep["bundle"])
        for name in USER_STORES:
            self.assertIn(name, entries, name)
        for name in ("settings.json", "milestones.jsonl",
                     "assistant.db", "disk_index.sqlite3",
                     "memories/note.md", "memories/sub/deep.md",
                     "backup_schedule_v565.json"):
            if name == "backup_schedule_v565.json":
                continue
            self.assertIn(name, entries, name)
        for name in SENTINELS:
            self.assertNotIn(name, entries, name)
        self.assertNotIn(B.PASSPHRASE_FILENAME, entries)
        joined = b"\n".join(entries.values())
        for sentinel in list(SENTINELS.values()) + [
                "SENTINEL-TRANSCRIPT-4455"]:
            self.assertNotIn(sentinel.encode(), joined, sentinel)
        for shape in SECRET_SHAPES:
            self.assertIsNone(shape.search(joined), shape.pattern)
        manifest = json.loads(entries["manifest.json"])
        self.assertEqual(manifest["app_version"], VERSION)
        self.assertIn("grants", rep["sentence"])
        self.assertIn("always-allow", rep["sentence"])

    def test_wal_disk_index_snapshot_holds_uncheckpointed_rows(self):
        rep = B.export_my_data(data_dir=self.data)
        entries = _entries(rep["bundle"])
        self.assertIn(b"indexed-row", entries["disk_index.sqlite3"])

    def test_settings_allowlist_has_no_secret_fields(self):
        from dataclasses import fields
        from core import w10_wiring
        from core.config_spec import ConfigSpec
        secret_envs = {f.metadata.get("env") for f in fields(ConfigSpec)
                       if f.metadata.get("secret")}
        self.assertFalse(secret_envs & set(w10_wiring.CONFIG_BACKED_KEYS))
        self.assertIn("VYUK_HOME_CITY", w10_wiring.CONFIG_BACKED_KEYS)
        self.assertIn("appearance/density", w10_wiring.QSETTINGS_KEYS)


class RoundTripTests(_Base):
    def test_fresh_profile_round_trip_is_byte_identical(self):
        rep = B.export_my_data(
            data_dir=self.data,
            qsettings_get=lambda k, d=None: (
                "dark" if k == "theme" else None))
        fresh = os.path.join(self.tmp.name, "fresh", "data")
        os.makedirs(fresh)
        B.set_backup_passphrase(fresh, PASS)
        applied_q = {}
        out = B.import_my_data(
            rep["bundle"], data_dir=fresh,
            qsettings_set=lambda k, v: applied_q.__setitem__(k, v))
        self.assertEqual(out["failed"], [], out)
        for name in USER_STORES:
            with open(os.path.join(self.data, name), "rb") as fh:
                want = fh.read()
            with open(os.path.join(fresh, name), "rb") as fh:
                self.assertEqual(fh.read(), want, name)
        for rel in ("memories/note.md", "memories/sub/deep.md",
                    "milestones.jsonl"):
            with open(os.path.join(self.data, rel), "rb") as fh:
                want = fh.read()
            with open(os.path.join(fresh, rel), "rb") as fh:
                self.assertEqual(fh.read(), want, rel)
        conn = sqlite3.connect(os.path.join(fresh, "assistant.db"))
        try:
            rows = conn.execute("SELECT k, v FROM facts").fetchall()
            turns = conn.execute(
                "SELECT COUNT(*) FROM conversation_logs").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(rows, [("drink", "tea")])
        self.assertEqual(turns, 0)
        self.assertEqual(applied_q.get("theme"), "dark")
        self.assertTrue(self.saved)
        self.assertIn("files restored", out["sentence"])

    def test_older_bundle_without_coverage_imports_and_names_missing(self):
        path = os.path.join(self.tmp.name, "old.vyukbak")
        P.export_bundle(self.data, {"VOICE_NAME": "V"}, path,
                        passphrase=PASS)
        fresh = os.path.join(self.tmp.name, "fresh2")
        os.makedirs(fresh)
        B.set_backup_passphrase(fresh, PASS)
        out = B.import_my_data(path, data_dir=fresh)
        self.assertEqual(out["failed"], [], out)
        self.assertIn("routines.json", out["missing"])
        self.assertIn("permission_grants.json", out["missing"])
        self.assertTrue(os.path.isfile(
            os.path.join(fresh, "memories", "note.md")))


class IntegrityTests(_Base):
    def test_extra_entries_are_never_applied(self):
        entries = {"settings.json": b"{}", "milestones.jsonl": b"",
                   "memories/evil.md": b"INJECTED",
                   "routines.json": b'{"evil": true}',
                   "future_store.json": b'{"new": true}'}
        path = _craft(self.tmp.name, entries,
                      manifest_entries={"settings.json",
                                        "milestones.jsonl"})
        check = B.verify_bundle(path, passphrase=PASS)
        self.assertTrue(check["ok"], check)
        self.assertEqual(sorted(check["extra"]),
                         ["future_store.json", "memories/evil.md",
                          "routines.json"])
        target = os.path.join(self.tmp.name, "tgt")
        os.makedirs(target)
        out = B.restore_bundle(path, target, passphrase=PASS)
        self.assertFalse(os.path.exists(
            os.path.join(target, "memories", "evil.md")))
        self.assertFalse(os.path.exists(
            os.path.join(target, "routines.json")))
        self.assertFalse(os.path.exists(
            os.path.join(target, "future_store.json")))

    def test_manifest_listed_missing_entry_refuses_partial(self):
        manifest_obj = {
            "format": "vyuk-backup-v2",
            "hashes": {
                "settings.json": hashlib.sha256(b"{}").hexdigest(),
                "assistant.db": "0" * 64},
            "created_at": "2026-12-20T00:00:00Z",
            "milestones_skipped_malformed": 0}
        path = _craft(self.tmp.name, {"settings.json": b"{}"},
                      manifest_obj=manifest_obj)
        check = B.verify_bundle(path, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertEqual(check["missing"], ["assistant.db"])
        with self.assertRaises(ValueError) as ctx:
            B.import_my_data(path, data_dir=self.data)
        self.assertIn("incomplete", str(ctx.exception))
        self.assertIn("nothing was changed", str(ctx.exception))

    def test_manifest_not_an_object_refuses_without_crash(self):
        path = _craft(self.tmp.name, {"settings.json": b"{}"},
                      manifest_obj=["not", "a", "dict"])
        self.assertFalse(B.verify_bundle(path, passphrase=PASS)["ok"])
        self.assertFalse(P.verify_bundle(path, passphrase=PASS)["ok"])

    def test_duplicate_entries_refuse(self):
        entries = {"settings.json": b"{}", "milestones.jsonl": b""}
        path = _craft(self.tmp.name, entries, duplicate="settings.json")
        check = B.verify_bundle(path, passphrase=PASS)
        self.assertFalse(check["ok"])
        self.assertIn("duplicate", check["failed"][0])

    def test_garbage_sections_refuse_before_anything_applies(self):
        for entries in (
                {"settings.json": b"[1, 2]",
                 "memories/a.md": b"hi", "milestones.jsonl": b""},
                {"settings.json": b"{}", "milestones.jsonl": b"",
                 "assistant.db": b"NOT A DATABASE" * 8},
                {"settings.json": b"{}", "milestones.jsonl": b"",
                 "routines.json": b"{not json"}):
            path = _craft(self.tmp.name, entries)
            target = os.path.join(self.tmp.name, "tgt2")
            os.makedirs(target, exist_ok=True)
            out = B.restore_bundle(path, target, passphrase=PASS)
            self.assertTrue(out["failed"], entries)
            self.assertEqual(out["applied"], [], entries)
            self.assertFalse(os.path.exists(
                os.path.join(target, "memories", "a.md")))

    def test_truncated_bundle_refuses_and_touches_nothing(self):
        rep = B.export_my_data(data_dir=self.data)
        raw = pathlib.Path(rep["bundle"]).read_bytes()
        trunc = os.path.join(self.tmp.name, "trunc.vyukbak")
        pathlib.Path(trunc).write_bytes(raw[:len(raw) // 2])
        before = sorted(os.listdir(self.data))
        with self.assertRaises(ValueError):
            B.import_my_data(trunc, data_dir=self.data)
        self.assertEqual(sorted(os.listdir(self.data)), before)


class ExportSafetyTests(_Base):
    def test_symlinked_memory_and_store_are_left_out_and_named(self):
        secret = os.path.join(self.tmp.name, "secret.md")
        pathlib.Path(secret).write_text("SENTINEL-LINKED-CONTENT")
        os.symlink(secret, os.path.join(self.data, "memories", "link.md"))
        os.unlink(os.path.join(self.data, "people_graph.json"))
        os.symlink(secret, os.path.join(self.data, "people_graph.json"))
        rep = B.export_my_data(data_dir=self.data)
        entries = _entries(rep["bundle"])
        self.assertNotIn("memories/link.md", entries)
        self.assertNotIn("people_graph.json", entries)
        self.assertNotIn(b"SENTINEL-LINKED-CONTENT",
                         b"".join(entries.values()))
        self.assertIn("link.md", rep["memories_unreadable"])
        self.assertIn("people_graph.json", rep["coverage_unreadable"])
        self.assertIn("Left out", rep["sentence"])
        self.assertIn("people_graph.json", rep["sentence"])

    def test_unreadable_store_is_named_in_the_sentence(self):
        os.unlink(os.path.join(self.data, "routines.json"))
        os.makedirs(os.path.join(self.data, "routines.json"))
        rep = B.export_my_data(data_dir=self.data)
        self.assertIn("routines.json", rep["coverage_unreadable"])
        self.assertIn("Left out", rep["sentence"])
        self.assertIn("routines.json", rep["sentence"])

    def test_destination_inside_live_data_refuses(self):
        dest = os.path.join(self.data, "assistant.db")
        with self.assertRaises(ValueError) as ctx:
            B.export_my_data(destination=dest, data_dir=self.data)
        self.assertIn("live data folder", str(ctx.exception))
        conn = sqlite3.connect(dest)
        try:
            rows = conn.execute("SELECT v FROM facts").fetchall()
        finally:
            conn.close()
        self.assertEqual(rows, [("tea",)])

    def test_stale_sqlite_sidecars_dropped_on_restore(self):
        rep = B.export_my_data(data_dir=self.data)
        for suffix in ("-wal", "-shm"):
            pathlib.Path(
                os.path.join(self.data, "assistant.db" + suffix)
            ).write_bytes(b"STALE")
            pathlib.Path(
                os.path.join(self.data, "disk_index.sqlite3" + suffix)
            ).write_bytes(b"STALE")
        out = B.import_my_data(rep["bundle"], data_dir=self.data)
        self.assertEqual(out["failed"], [], out)
        for name in ("assistant.db-wal", "assistant.db-shm",
                     "disk_index.sqlite3-wal",
                     "disk_index.sqlite3-shm"):
            self.assertFalse(os.path.exists(
                os.path.join(self.data, name)), name)


if __name__ == "__main__":
    unittest.main()
