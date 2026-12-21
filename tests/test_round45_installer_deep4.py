import base64
import hashlib
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core import install_polish as ip
from core import lifecycle
from core import setup_pieces as sp
from core.health import asset_repair as ar

ROOT = Path(__file__).resolve().parent.parent


def envelope(backend="dpapi", payload=None):
    raw = payload if payload is not None else os.urandom(48)
    return "VYUKENC1:%s:%s" % (
        backend, base64.b64encode(raw).decode("ascii"))


class TokenSignalTests(unittest.TestCase):
    def test_envelope_token_counts_signed_in(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "gemini_token.json"
            path.write_text(envelope(), encoding="utf-8")
            self.assertTrue(sp._token_present(path))
            path.write_text(envelope("machine-key"), encoding="utf-8")
            self.assertTrue(sp._token_present(path))

    def test_fake_envelope_and_error_dict_do_not_count(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "gemini_token.json"
            for text in (
                    "VYUKENC1:dpapi:not!base64!",
                    "VYUKENC1:banana:" + base64.b64encode(
                        os.urandom(48)).decode("ascii"),
                    "VYUKENC1:dpapi:" + base64.b64encode(
                        b"tiny").decode("ascii"),
                    json.dumps({"error": "revoked"}),
                    json.dumps({"refresh_token": "  "}),
                    json.dumps({"unrelated": "value"})):
                path.write_text(text, encoding="utf-8")
                self.assertFalse(sp._token_present(path), text[:40])

    def test_none_plaintext_envelope_needs_real_token_inside(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "google_token.json"
            good = json.dumps({"refresh_token": "abc"}).encode()
            path.write_text(envelope("none-plaintext", good),
                            encoding="utf-8")
            self.assertTrue(sp._token_present(path))
            bad = json.dumps({"error": "revoked"}).encode()
            path.write_text(envelope("none-plaintext", bad),
                            encoding="utf-8")
            self.assertFalse(sp._token_present(path))

    def test_keyring_token_counts_only_for_default_dir(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "gemini_token.json"
            stored = json.dumps({"refresh_token": "abc"})
            with mock.patch(
                    "core.google_services_token._keyring_token_read",
                    return_value=stored):
                self.assertTrue(sp._token_present(
                    path, "gemini_token.json", True))
                self.assertFalse(sp._token_present(
                    path, "gemini_token.json", False))

    def test_live_signals_envelope_files_read_done(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "gemini_token.json").write_text(
                envelope(), encoding="utf-8")
            (root / "google_token.json").write_text(
                envelope(), encoding="utf-8")

            class Grants:
                def get_state(self, _pid):
                    return "granted"

            sig = sp.live_signals(data_dir=root, grants=Grants(),
                                  browser_probe=lambda: True)
            self.assertTrue(all(sig.values()), sig)


class BrowserAndSnoozeShapeTests(unittest.TestCase):
    def test_browser_connected_only_true_counts(self):
        with mock.patch(
                "core.browser.extension_route.extension_probe",
                return_value=("false", "no")), mock.patch(
                "core.desktop.browser_enable._is_connected",
                return_value="false"):
            self.assertFalse(sp.browser_connected())
        with mock.patch(
                "core.browser.extension_route.extension_probe",
                return_value=(True, "")):
            self.assertTrue(sp.browser_connected())

    def test_snooze_shapes_never_raise_or_store_garbage(self):
        self.assertTrue(sp.snooze_until(now="tomorrow"))
        store = sp.write_snooze({}, "x" * 100000)
        self.assertEqual(store[sp.SNOOZED_UNTIL_KEY], "")
        store = sp.write_snooze({}, "2030-01-01T00:00:00")
        self.assertEqual(store[sp.SNOOZED_UNTIL_KEY],
                         "2030-01-01T00:00:00")


class ProgressHonestyTests(unittest.TestCase):
    def test_pct_derives_from_bytes_not_snapshot_claim(self):
        prog = {
            "stages": [{"stage": "brain", "state": "downloading",
                        "done_bytes": 10, "total_bytes": 1000,
                        "pct": 100}],
            "ready": {}, "complete": False, "state": "downloading",
            "overall_done_bytes": 10, "overall_total_bytes": 1000,
            "overall_pct": 100}
        out = ip.describe_pack_progress(prog)
        self.assertIn("(1%)", out["stage_lines"][0])
        self.assertIn("(1%)", out["overall_line"])

    def test_complete_claim_with_active_stage_is_not_complete(self):
        prog = {
            "stages": [{"stage": "brain", "state": "downloading",
                        "done_bytes": 5, "total_bytes": 10}],
            "ready": {"ears": True, "voice": True, "brain": True},
            "complete": True, "state": "downloading"}
        out = ip.describe_pack_progress(prog)
        self.assertNotEqual(out["headline"], "VYUK is fully set up.")

    def test_failed_stage_not_listed_working_now(self):
        prog = {
            "stages": [{"stage": "brain", "state": "failed",
                        "error": "no net"}],
            "ready": {"ears": True, "voice": True, "brain": True},
            "complete": False, "state": "failed",
            "last_error": "no net"}
        out = ip.describe_pack_progress(prog)
        self.assertNotIn("Brain", out["works_now"].split(".")[0])

    def test_upgrade_and_tier_and_size_shapes(self):
        self.assertIsNone(ip.upgrade_line(
            bundled_tier="lite", ram_tier="balanced",
            downloaded_tier="quality"))
        self.assertIn("Balanced", ip.upgrade_line(
            bundled_tier="lite", ram_tier="balanced",
            downloaded_tier="balanced"))
        from core.model_tiers import MODEL_TIERS
        name = MODEL_TIERS["lite"]["file"]
        self.assertEqual(ip.tier_of_filename(name.upper()), "lite")
        self.assertEqual(
            ip.tier_of_filename("models\\" + name), "lite")
        self.assertIsNone(ip.tier_of_filename(None))
        self.assertLess(len(ip.format_bytes(10 ** 30)), 20)


class RepairManifestTests(unittest.TestCase):
    def test_digest_spellings_refuse(self):
        digest = hashlib.sha256(b"good").hexdigest()
        for bad in (" " + digest[:63], "0x" + digest[:62],
                    "+" + digest[:63], digest[:63] + "g"):
            with self.assertRaises(ValueError):
                ar.load_manifest({"files": {"a.txt": bad}})

    def test_duplicate_manifest_keys_refuse(self):
        digest = hashlib.sha256(b"good").hexdigest()
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "install_manifest.json"
            path.write_text(
                '{"files":{"a.txt":"' + "0" * 64 +
                '","a.txt":"' + digest + '"}}', encoding="utf-8")
            with self.assertRaises(ValueError):
                ar.load_manifest(path)

    def test_control_character_path_refuses(self):
        digest = hashlib.sha256(b"good").hexdigest()
        for bad in ("a\nb.txt", "a\tb.txt", "a\x7fb.txt"):
            with self.assertRaises(ValueError):
                ar.load_manifest({"files": {bad: digest}})


class RepairContainmentTests(unittest.TestCase):
    def _setup(self, td):
        root = Path(td)
        tree = root / "tree"
        pristine = root / "pristine"
        tree.mkdir()
        pristine.mkdir()
        (pristine / "a.txt").write_bytes(b"good")
        digest = hashlib.sha256(b"good").hexdigest()
        return root, tree, pristine, {"files": {"a.txt": digest}}

    def test_symlink_tree_root_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root, _tree, pristine, manifest = self._setup(td)
            outside = root / "outside"
            outside.mkdir()
            (outside / "a.txt").write_bytes(b"bad!")
            link = root / "linktree"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest("symlinks unavailable")
            report = ar.repair_tree(link, manifest, pristine)
            self.assertEqual(report.repaired, [])
            self.assertEqual(report.unrepairable[0].reason,
                             "symlink-tree-refused")
            self.assertEqual((outside / "a.txt").read_bytes(), b"bad!")

    def test_encrypted_zip_entry_is_unrepairable_not_crash(self):
        with tempfile.TemporaryDirectory() as td:
            root, tree, _pristine, manifest = self._setup(td)
            (tree / "a.txt").write_bytes(b"bad!")
            zpath = root / "p.zip"
            with zipfile.ZipFile(zpath, "w") as archive:
                archive.writestr("a.txt", b"good")
            data = bytearray(zpath.read_bytes())
            data[6] |= 1
            idx = data.find(b"PK\x01\x02")
            data[idx + 8] |= 1
            zpath.write_bytes(bytes(data))
            report = ar.repair_tree(tree, manifest, zpath)
            self.assertEqual(report.repaired, [])
            self.assertEqual(len(report.unrepairable), 1)
            self.assertIn("bad-pristine-zip",
                          report.unrepairable[0].reason)

    def test_backslash_zip_entry_repairs(self):
        with tempfile.TemporaryDirectory() as td:
            root, tree, _pristine, _manifest = self._setup(td)
            digest = hashlib.sha256(b"good").hexdigest()
            (tree / "sub").mkdir()
            (tree / "sub" / "b.txt").write_bytes(b"bad!")
            zpath = root / "p.zip"
            with zipfile.ZipFile(zpath, "w") as archive:
                archive.writestr("sub\\b.txt", b"good")
            report = ar.repair_tree(
                tree, {"files": {"sub/b.txt": digest}}, zpath)
            self.assertEqual(report.repaired, ["sub/b.txt"])
            self.assertEqual((tree / "sub" / "b.txt").read_bytes(),
                             b"good")


class LifecycleShapeTests(unittest.TestCase):
    def test_duplicate_consent_keys_read_not_consented(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / lifecycle.CONSENT_FILENAME
            path.write_text(
                '{"autostart_consent": false,'
                ' "autostart_consent": true}', encoding="utf-8")
            self.assertFalse(lifecycle.get_autostart_consent(td))

    def test_record_shapes_bounded(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / lifecycle.CONSENT_FILENAME
            path.write_text(json.dumps({
                "autostart_consent": True,
                "autostart_consent_ts": "x" * 5000}),
                encoding="utf-8")
            record = lifecycle.read_record(td)
            self.assertTrue(record["autostart_consent"])
            self.assertIsNone(record["autostart_consent_ts"])

    def test_adapter_state_and_message_shapes(self):
        class Weird:
            def set_autostart(self, enabled):
                return "ok\nFORGED LINE"

            def autostart_enabled(self):
                return "false"

        with tempfile.TemporaryDirectory() as td:
            lifecycle.record_autostart_consent(True, td)
            result = lifecycle.set_autostart(True, td, Weird())
            self.assertFalse(result.applied)
            self.assertIsNone(result.enabled)
            self.assertNotIn("\n", result.message)
        self.assertIsNone(lifecycle.current_autostart_state(Weird()))
        self.assertIs(
            lifecycle.FakeAutostartAdapter(
                enabled="false").autostart_enabled(), False)


class InstallerScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.iss = (ROOT / "installer" / "vyuk.iss").read_text(
            encoding="utf-8")

    def test_recorded_delete_choice_consulted(self):
        self.assertIn("RecordedDeleteChoice", self.iss)
        self.assertIn("lifecycle_v565.json", self.iss)
        self.assertIn("SawDelete and not SawKeep", self.iss)
        self.assertIn(
            "UninstallDeleteData := "
            "UninstallDataPage.SelectedValueIndex = 1", self.iss)

    def test_silent_install_disk_check_uses_dir_param(self):
        self.assertIn("{param:DIR|}", self.iss)
        self.assertIn("ExtractFileDrive(DirParam)", self.iss)


if __name__ == "__main__":
    unittest.main()
