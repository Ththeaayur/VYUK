from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import config as config_mod
from core.health import integrity, updater, updater_first_boot
from core.health import updater_paths
from core.update_voice_tools import check_for_updates
from core.version import VERSION
from core.wave4f_voice_tools import download_update, rollback_update


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _test_sign(seed: bytes, message: bytes):
    digest = hashlib.sha512(seed).digest()
    a_bytes = bytearray(digest[:32])
    a_bytes[0] &= 248
    a_bytes[31] &= 127
    a_bytes[31] |= 64
    a = int.from_bytes(a_bytes, "little")
    pub = updater._ed_encode(updater._ed_mul(updater._ED_BASE, a))
    r = int.from_bytes(
        hashlib.sha512(digest[32:] + message).digest(),
        "little") % updater._ED_L
    enc_r = updater._ed_encode(updater._ed_mul(updater._ED_BASE, r))
    k = int.from_bytes(
        hashlib.sha512(enc_r + pub + message).digest(),
        "little") % updater._ED_L
    s = (r + k * a) % updater._ED_L
    return pub, enc_r + s.to_bytes(32, "little")


class FrozenGateCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="batch1_updater_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp) / "pkg"
        (self.root / "core").mkdir(parents=True)
        (self.root / "core" / "version.py").write_text(
            f'VERSION = "{VERSION}"\n', encoding="utf-8")
        self.old_env = os.environ.get("NOVA_APP_ROOT")
        os.environ["NOVA_APP_ROOT"] = str(self.root)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self.old_env is None:
            os.environ.pop("NOVA_APP_ROOT", None)
        else:
            os.environ["NOVA_APP_ROOT"] = self.old_env

    def _frozen_windows(self):
        return mock.patch.multiple(
            sys, platform="win32", frozen=True, create=True)

    def _stage_marker(self, version="9.9.9"):
        staged = self.root / "data" / "update_staging" / version
        staged.mkdir(parents=True, exist_ok=True)
        (staged / "core").mkdir(exist_ok=True)
        (staged / "core" / "version.py").write_text(
            f'VERSION = "{version}"\n', encoding="utf-8")
        inventory = {
            "core/version.py": _sha(f'VERSION = "{version}"\n')}
        marker = {"version": version, "files": inventory,
                  "staged_at": "2026-12-12T00:00:00+00:00"}
        (self.root / "data" / "update_staging" / "staged.json").write_text(
            json.dumps(marker), encoding="utf-8")
        return staged

    def test_stage_refuses_honestly_on_frozen_windows(self):
        info = {"version": "9.9.9",
                "url": "https://example.invalid/vyuk-update.zip",
                "sha256": "0" * 64, "notes": ""}
        with self._frozen_windows():
            result = updater.download_and_stage(info)
        self.assertEqual(result["state"], "needs_manual")
        self.assertTrue(result["manual_install"])
        self.assertIn("https://ththeaayur.github.io/VYUK/",
                      result["message"])
        self.assertIn("cannot update itself in place",
                      result["message"])
        self.assertFalse(
            (self.root / "data" / "update_staging").exists())

    def test_apply_refuses_and_clears_stale_staging(self):
        self._stage_marker()
        with self._frozen_windows():
            result = updater.apply_staged()
            again = updater.apply_staged()
        self.assertEqual(result["state"], "needs_manual")
        self.assertEqual(result["version"], "9.9.9")
        self.assertIn("Download the new installer",
                      result["message"])
        self.assertEqual(again, {"state": "none"})
        self.assertFalse(
            (self.root / "data" / "update_staging").exists())
        self.assertEqual(
            (self.root / "core" / "version.py").read_text(
                encoding="utf-8"),
            f'VERSION = "{VERSION}"\n')
        notice = updater.read_and_clear_startup_notice()
        self.assertIn("https://ththeaayur.github.io/VYUK/", notice)

    def test_apply_with_nothing_staged_is_none(self):
        with self._frozen_windows():
            self.assertEqual(updater.apply_staged(),
                             {"state": "none"})

    def test_pending_and_rollback_do_not_pretend(self):
        self._stage_marker()
        backup = self.root / "data" / "update_backup" / "0.0.1"
        (backup / "core").mkdir(parents=True)
        (backup / "core" / "version.py").write_text(
            'VERSION = "0.0.1"\n', encoding="utf-8")
        with self._frozen_windows():
            pending = updater.pending_update()
            self.assertEqual(pending["state"], "needs_manual")
            self.assertTrue(pending["manual_install"])
            self.assertEqual(pending["version"], "9.9.9")
            self.assertIn("Download the new installer",
                          pending["message"])
            available = updater.rollback_available()
            result = updater.rollback_to_previous()
        self.assertFalse(available["available"])
        self.assertTrue(available["manual_install"])
        self.assertEqual(result["state"], "needs_manual")
        self.assertIn("cannot roll back in place",
                      result["message"])
        self.assertFalse(
            (self.root / "data" / "update_apply.json").exists())

    def test_first_boot_never_false_passes_frozen(self):
        (self.root / "core" / "version.py").write_text(
            'VERSION = "9.9.9"\n', encoding="utf-8")
        applied = {"state": "applied", "from": VERSION,
                   "to": "9.9.9"}
        with self._frozen_windows():
            result = updater_first_boot.run_first_boot_gate(applied)
        self.assertEqual(result["state"], "not_applicable")
        self.assertNotEqual(result["state"], "ok")
        self.assertNotEqual(result["state"], "rolled_back")
        self.assertIn("https://ththeaayur.github.io/VYUK/",
                      result["message"])

    def test_voice_wording_is_the_manual_install_line(self):
        result = {"state": "available", "version": "9.9.9",
                  "current_version": VERSION, "notes": "",
                  "manual_install": True,
                  "download_url": updater._DOWNLOAD_PAGE_URL,
                  "message": updater._manual_install_message("9.9.9")}
        line = check_for_updates(result)
        self.assertIn("cannot update itself in place", line)
        self.assertIn("https://ththeaayur.github.io/VYUK/", line)
        with mock.patch("core.health.updater.check",
                        return_value=result), \
                mock.patch(
                    "core.health.updater.download_and_stage",
                    side_effect=AssertionError("stage ran")):
            self.assertEqual(download_update(), line)
        with self._frozen_windows():
            rollback_line = rollback_update()
        self.assertIn("cannot roll back in place", rollback_line)

    def test_source_stage_gate_does_not_trigger(self):
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(sys, "frozen", False,
                                  create=True):
            result = updater.download_and_stage(
                {"version": "bad"}, allow_on_unknown_metered=True)
        self.assertEqual(result["state"], "error")
        self.assertNotEqual(result["state"], "needs_manual")

    def test_source_apply_still_applies(self):
        version = "9.9.9"
        staged_files = {
            "core/version.py": f'VERSION = "{version}"\n',
            "core/other.py": "NEW\n",
        }
        staged = self.root / "data" / "update_staging" / version
        for rel, text in staged_files.items():
            path = staged / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        manifest = json.dumps(
            {"format": 1,
             "files": {rel: _sha(text)
                       for rel, text in staged_files.items()}},
            indent=2).encode("utf-8")
        (staged / "install_manifest.json").write_bytes(manifest)
        pub, sig = _test_sign(bytes(range(32)), manifest)
        (staged / "install_manifest.json.sig").write_text(
            base64.b64encode(sig).decode("ascii"), encoding="utf-8")
        inventory = {}
        for path in staged.rglob("*"):
            if path.is_file():
                inventory[path.relative_to(staged).as_posix()] = \
                    hashlib.sha256(path.read_bytes()).hexdigest()
        marker = {"version": version, "files": inventory}
        (self.root / "data" / "update_staging" / "staged.json").write_text(
            json.dumps(marker), encoding="utf-8")
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.object(sys, "frozen", False,
                                  create=True), \
                mock.patch.object(
                    integrity, "PINNED_UPDATE_PUBLIC_KEY", pub):
            result = updater.apply_staged()
        self.assertEqual(result["state"], "applied", result)
        self.assertEqual(result["to"], version)
        self.assertEqual(
            (self.root / "core" / "other.py").read_text(
                encoding="utf-8"), "NEW\n")


class DataDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="batch1_datadir_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.old_env = os.environ.pop("NOVA_APP_ROOT", None)
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self.old_env is not None:
            os.environ["NOVA_APP_ROOT"] = self.old_env

    def test_data_dir_roots_at_config_data_dir(self):
        target = Path(self.tmp) / "appdata" / "VYUK" / "data"
        with mock.patch.object(config_mod, "DATA_DIR", target), \
                mock.patch.object(sys, "frozen", False,
                                  create=True):
            self.assertEqual(updater_paths._data_dir(), target)
            self.assertEqual(updater_paths._staging_dir(),
                             target / "update_staging")

    def test_test_seam_still_roots_at_fake_package(self):
        fake = Path(self.tmp) / "pkg"
        fake.mkdir()
        os.environ["NOVA_APP_ROOT"] = str(fake)
        self.assertEqual(updater_paths._data_dir(),
                         fake.resolve() / "data")

    def test_legacy_state_migration_copies_files_and_dirs(self):
        legacy = Path(self.tmp) / "legacy"
        target = Path(self.tmp) / "target"
        (legacy / "update_staging").mkdir(parents=True)
        (legacy / "update_staging" / "staged.json").write_text(
            "{}", encoding="utf-8")
        (legacy / "update_install_id").write_text(
            "abc123\n", encoding="utf-8")
        (legacy / "update_cohorts.json").write_text(
            '{"cohorts": ["early"]}', encoding="utf-8")
        target.mkdir()
        (target / "update_cohorts.json").write_text(
            '{"cohorts": []}', encoding="utf-8")
        copied = updater_paths._migrate_legacy_state(legacy, target)
        self.assertEqual(copied, ["update_install_id",
                                  "update_staging"])
        self.assertEqual(
            (target / "update_install_id").read_text(
                encoding="utf-8"), "abc123\n")
        self.assertEqual(
            (target / "update_cohorts.json").read_text(
                encoding="utf-8"), '{"cohorts": []}')
        self.assertTrue(
            (target / "update_staging" / "staged.json").exists())
        self.assertFalse((legacy / "update_install_id").exists())
        self.assertFalse((legacy / "update_staging").exists())
        self.assertTrue(updater_paths._legacy_migration_complete(
            legacy, target))


if __name__ == "__main__":
    unittest.main()
