import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))


def _iss():
    return (REPO / "installer" / "vyuk.iss").read_text(encoding="utf-8")


class UninstallerResidue(unittest.TestCase):
    def test_uninstall_removes_autostart_run_value(self):
        iss = _iss()
        self.assertIn("RegDeleteValue(HKEY_CURRENT_USER,", iss)
        self.assertIn(
            "'Software\\Microsoft\\Windows\\CurrentVersion\\Run', 'Nova'",
            iss)

    def test_delete_data_removes_env_and_registry_settings(self):
        iss = _iss()
        self.assertIn("DeleteFile(ExpandConstant('{app}\\.env'))", iss)
        self.assertIn(
            "DeleteFile(ExpandConstant('{app}\\_internal\\.env'))", iss)
        self.assertIn(
            "RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, "
            "'Software\\NovaAI')", iss)
        self.assertIn(
            "RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, "
            "'Software\\VYUK')", iss)

    def test_delete_data_still_removes_data_dirs(self):
        iss = _iss()
        for target in ("{app}\\data", "{app}\\_internal\\data",
                       "{localappdata}\\VYUK"):
            self.assertIn(f"DelTree(ExpandConstant('{target}')", iss)

    def test_uninstall_page_discloses_keyring_and_extension(self):
        iss = _iss()
        self.assertIn("Windows Credential Manager", iss)
        self.assertIn("browser extension stay", iss)

    def test_upgrade_clears_stale_browser_extension(self):
        iss = _iss()
        self.assertIn("[InstallDelete]", iss)
        self.assertIn(
            'Type: filesandordirs; Name: "{app}\\browser_extension"',
            iss)

    def test_upgrade_never_install_deletes_data_or_env(self):
        iss = _iss()
        section = iss.split("[InstallDelete]")[1].split("[Files]")[0]
        self.assertNotIn("data", section)
        self.assertNotIn(".env", section)
        self.assertNotIn("_internal", section)


class FrozenAutostartCommand(unittest.TestCase):
    def test_frozen_command_is_exe_plus_minimized_only(self):
        from core import presence
        had = hasattr(sys, "frozen")
        old = getattr(sys, "frozen", None)
        sys.frozen = True
        try:
            command = presence.autostart_command()
        finally:
            if had:
                sys.frozen = old
            else:
                del sys.frozen
        if sys.platform != "darwin":
            self.assertTrue(command.endswith("--minimized"))
            self.assertNotIn("main.py", command)
            self.assertNotIn("pythonw", command)


class ConfigVersionShapes(unittest.TestCase):
    def test_future_version_is_diagnosed_not_silent(self):
        from core import config_spec
        spec = config_spec.build_spec(
            environ={"VYUK_CONFIG_VERSION": "99"})
        self.assertEqual(spec.version, 99)
        messages = [d.get("message", "") + d.get("reason", "")
                    for d in config_spec.spec_diagnostics()]
        self.assertTrue(
            any("newer" in m and "downgrade" in m for m in messages),
            config_spec.spec_diagnostics())

    def test_negative_version_treated_as_pre_spec(self):
        from core import config_spec
        spec = config_spec.build_spec(
            environ={"VYUK_CONFIG_VERSION": "-5"})
        self.assertEqual(spec.version, 0)
        migrated, version = config_spec.migrate_stored(
            {"VOICE_NAME": "Aoede"}, -5, set())
        self.assertEqual(migrated["VOICE_NAME"], "Charon")
        self.assertEqual(version, config_spec.CONFIG_VERSION)

    def test_future_version_migration_is_noop(self):
        from core import config_spec
        migrated, version = config_spec.migrate_stored(
            {"VOICE_NAME": "Aoede"}, 99, set())
        self.assertEqual(migrated["VOICE_NAME"], "Aoede")
        self.assertEqual(version, 99)


class DataMigrationDiffering(unittest.TestCase):
    def _dirs(self, td):
        src = Path(td) / "src"
        tgt = Path(td) / "tgt"
        src.mkdir()
        tgt.mkdir()
        return src, tgt

    def test_same_size_differing_content_is_differing(self):
        from core.config import copy_missing_file
        with tempfile.TemporaryDirectory() as td:
            src, tgt = self._dirs(td)
            (src / "s.json").write_text('{"voice":"Charon"}')
            (tgt / "s.json").write_text('{"voice":"AoedeX"}')
            self.assertEqual(
                copy_missing_file(src / "s.json", tgt / "s.json"),
                "differing")
            self.assertEqual((tgt / "s.json").read_text(),
                             '{"voice":"AoedeX"}')

    def test_same_size_same_content_is_present(self):
        from core.config import copy_missing_file
        with tempfile.TemporaryDirectory() as td:
            src, tgt = self._dirs(td)
            (src / "s.json").write_text('{"voice":"Charon"}')
            (tgt / "s.json").write_text('{"voice":"Charon"}')
            os.utime(tgt / "s.json", (1000000, 1000000))
            self.assertEqual(
                copy_missing_file(src / "s.json", tgt / "s.json"),
                "present")

    def test_differing_file_retried_after_target_removed(self):
        from core.config import _migrate_data_dir
        with tempfile.TemporaryDirectory() as td:
            src, tgt = self._dirs(td)
            (src / "a.txt").write_text("legacy-a-content-long")
            (src / "b.txt").write_text("legacy-b")
            (tgt / "a.txt").write_text("newer")
            self.assertTrue(_migrate_data_dir(tgt, src))
            self.assertEqual((tgt / "a.txt").read_text(), "newer")
            self.assertTrue((tgt / "b.txt").exists())
            (tgt / "a.txt").unlink()
            self.assertTrue(_migrate_data_dir(tgt, src))
            self.assertEqual((tgt / "a.txt").read_text(),
                             "legacy-a-content-long")

    def test_deleted_migrated_file_not_resurrected(self):
        from core.config import _migrate_data_dir
        with tempfile.TemporaryDirectory() as td:
            src, tgt = self._dirs(td)
            (src / "a.txt").write_text("legacy-a")
            self.assertTrue(_migrate_data_dir(tgt, src))
            (tgt / "a.txt").unlink()
            self.assertTrue(_migrate_data_dir(tgt, src))
            self.assertFalse((tgt / "a.txt").exists())


class OldSchemaMemoryDb(unittest.TestCase):
    def test_pre_source_column_db_migrates_and_saves(self):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "assistant.db"
            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE facts (id INTEGER PRIMARY KEY "
                "AUTOINCREMENT, category TEXT NOT NULL DEFAULT "
                "'general', key TEXT NOT NULL, value TEXT NOT NULL, "
                "created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, "
                "UNIQUE(category, key))")
            conn.execute(
                "INSERT INTO facts(category, key, value) "
                "VALUES('general', 'name', 'Aayur')")
            conn.commit()
            conn.close()
            from core.memory.memory import MemoryStore
            store = MemoryStore(db_path=str(db))
            facts = {f["key"]: f["value"]
                     for f in store.get_all_facts()}
            self.assertEqual(facts.get("name"), "Aayur")
            store.save_fact("general", "city", "Pune")
            facts = {f["key"]: f["value"]
                     for f in store.get_all_facts()}
            self.assertEqual(facts.get("city"), "Pune")
            self.assertEqual(facts.get("name"), "Aayur")


class CleanUninstallInfoHonesty(unittest.TestCase):
    def test_info_names_keyring_and_extension_residue(self):
        from gui.pf_citizenship import clean_uninstall_info
        info = clean_uninstall_info()
        self.assertIn("Credential Manager", info["manual_steps"])
        self.assertIn("extension", info["manual_steps"])
        self.assertIn(".env", info["settings_location"])
        self.assertIn("Delete my data", info["manual_steps"])


if __name__ == "__main__":
    unittest.main()
