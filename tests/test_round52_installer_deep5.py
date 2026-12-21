import hashlib
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

from core import install_polish as ip
from core import lifecycle as lc
from core import setup_pieces as sp
from core.health import asset_repair as ar

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location(
    "check_lite_pack52", ROOT / "installer" / "check_lite_pack.py")
CLP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CLP)


class ProgressShapeTests(unittest.TestCase):
    def test_unhashable_stage_and_current_do_not_crash(self):
        out = ip.describe_pack_progress({
            "state": "downloading",
            "current_stage": ["ears"],
            "stages": [{"stage": ["ears"], "state": "done"},
                       {"stage": {"x": 1}, "state": "failed"}]})
        self.assertIn("couldn't finish", out["headline"])
        self.assertEqual(len(out["stage_lines"]), 2)
        out = ip.describe_pack_progress({
            "state": "downloading", "current_stage": ["ears"],
            "stages": []})
        self.assertIn("downloading the pack", out["headline"])

    def test_huge_int_counts_do_not_crash(self):
        self.assertEqual(ip.format_bytes(10 ** 400), "1000000 GB")
        out = ip.describe_pack_progress({
            "overall_done_bytes": 10 ** 400,
            "overall_total_bytes": 10 ** 401,
            "overall_pct": 10 ** 400,
            "stages": [{"stage": "ears", "state": "downloading",
                        "done_bytes": 10 ** 400,
                        "total_bytes": 10 ** 401,
                        "pct": 10 ** 400}]})
        self.assertIn("Overall:", out["overall_line"])


class ProgressEchoTests(unittest.TestCase):
    def test_error_echo_strips_hidden_characters(self):
        out = ip.describe_pack_progress({
            "state": "failed",
            "last_error": "bad\u202eevil\u200b\u0085next"})
        self.assertNotIn("\u202e", out["headline"])
        self.assertNotIn("\u200b", out["headline"])
        self.assertNotIn("\u0085", out["headline"])

    def test_state_spelling_variants_read_true_state(self):
        out = ip.describe_pack_progress({
            "stages": [{"stage": "ears", "state": " Done "},
                       {"stage": "voice", "state": "FAILED"},
                       {"stage": "brain",
                        "state": "everything ready"}]})
        self.assertEqual(out["stage_lines"][0],
                         "Listening (speech recognition): Done")
        self.assertEqual(out["stage_lines"][1],
                         "Voice: Couldn't download")
        self.assertEqual(out["stage_lines"][2], "Brain: Waiting")
        self.assertIn("couldn't finish", out["headline"])


class DeclineCaseTests(unittest.TestCase):
    def test_case_variants_of_declines_count(self):
        self.assertEqual(
            sp.read_declines({sp.DECLINED_KEY: "Google;MIC; Browser "}),
            {"google", "mic", "browser"})
        store = sp.write_declines({}, {"Google", "MIC"})
        self.assertEqual(sp.read_declines(store), {"google", "mic"})
        states = sp.piece_states({}, {"Google"})
        self.assertEqual(states["google"], "declined")


class BlankDirTests(unittest.TestCase):
    def test_blank_data_dir_never_reads_or_writes_cwd(self):
        with tempfile.TemporaryDirectory() as td:
            old = os.getcwd()
            os.chdir(td)
            try:
                Path("gemini_token.json").write_text(
                    json.dumps({"refresh_token": "x"}),
                    encoding="utf-8")
                Path(lc.CONSENT_FILENAME).write_text(
                    json.dumps(
                        {"uninstall_data_choice": "delete"}),
                    encoding="utf-8")

                class Grants:
                    def get_state(self, _pid):
                        return "denied"

                signals = sp.live_signals(
                    data_dir="  ", grants=Grants(),
                    browser_probe=lambda: False)
                self.assertFalse(signals["google"])
                self.assertIsNone(lc.get_uninstall_data_choice(""))
                self.assertFalse(lc.get_autostart_consent(123))
            finally:
                os.chdir(old)


class TokenShapeTests(unittest.TestCase):
    def test_duplicate_keys_and_hidden_only_token_refuse(self):
        self.assertFalse(sp._token_text_usable(
            '{"refresh_token": "", "refresh_token": "x"}'))
        self.assertFalse(sp._token_text_usable(
            json.dumps({"refresh_token": "\u200b\u202e\u0085"})))
        self.assertTrue(sp._token_text_usable(
            json.dumps({"refresh_token": "real"})))


class ManifestShapeTests(unittest.TestCase):
    def test_nfc_nfd_duplicate_and_bidi_path_refuse(self):
        with self.assertRaises(ValueError):
            ar.load_manifest({"files": {
                "caf\u00e9.txt": "a" * 64,
                "cafe\u0301.txt": "b" * 64}})
        with self.assertRaises(ValueError):
            ar.load_manifest({"files": {
                "evil\u202etxt.exe": "a" * 64}})

    def test_error_echo_is_bounded(self):
        with self.assertRaises(ValueError) as caught:
            ar.load_manifest({"files": {"../" + "x" * 5000: "a" * 64}})
        self.assertLess(len(str(caught.exception)), 200)


class RepairBlankTests(unittest.TestCase):
    def test_blank_tree_and_pristine_refuse(self):
        manifest = {"files": {"a.txt": "0" * 64}}
        with self.assertRaises(ValueError):
            ar.verify_tree("", manifest)
        with tempfile.TemporaryDirectory() as td:
            report = ar.repair_tree(td, manifest, "  ")
            self.assertEqual(report.repaired, [])
            self.assertIn("pristine-source-blank-or-junk",
                          report.unrepairable[0].reason)
            with self.assertRaises(ValueError):
                ar.repair_tree(123, manifest, td)


class LitePackStagingTests(unittest.TestCase):
    def _stage(self, root):
        (root / "voices" / "kokoro").mkdir(parents=True)
        (root / "whisper").mkdir(parents=True)
        (root / "voices" / "kokoro"
         / "kokoro-v1.0.onnx").write_bytes(b"x" * 1_000_001)
        (root / "voices" / "kokoro"
         / "voices-v1.0.bin").write_bytes(b"x" * 100_001)
        (root / "whisper" / "model.bin").write_bytes(
            b"x" * 10_000_001)
        return root

    def test_whisper_snapshot_needs_companion_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._stage(Path(td))
            ok, lines, _total = CLP.check_lite_pack(
                root, whisper_only=True)
            self.assertFalse(ok)
            self.assertTrue(any("config.json" in ln
                                for ln in lines), lines)
            for mate in ("config.json", "tokenizer.json",
                         "vocabulary.txt"):
                (root / "whisper" / mate).write_text(
                    "{}", encoding="utf-8")
            ok, lines, _total = CLP.check_lite_pack(
                root, whisper_only=True)
            self.assertTrue(ok, lines)

    def test_kokoro_extra_staged_bytes_count(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._stage(Path(td))
            (root / "voices" / "kokoro" / "junk.bin").write_bytes(
                b"x" * 5_000_000)
            ok, lines, total = CLP.check_lite_pack(
                root, kokoro_only=True)
            self.assertTrue(ok, lines)
            self.assertEqual(total, 1_000_001 + 100_001 + 5_000_000)
            self.assertTrue(any("extra staged" in ln
                                for ln in lines), lines)


class InstallerScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.iss = (ROOT / "installer" / "vyuk.iss").read_text(
            encoding="utf-8")

    def test_data_size_units_and_disk_drive_choice(self):
        self.assertIn("function FormatDataSize", self.iss)
        self.assertIn("'%.1f MB'", self.iss)
        self.assertNotIn("FormatGBSize", self.iss)
        self.assertIn("ExpandConstant('{src}')", self.iss)

    def test_recorded_choice_match_is_anchored(self):
        self.assertIn(
            "#10'  \"uninstall_data_choice\": \"delete\"'", self.iss)
        self.assertNotIn(
            "Pos('\"uninstall_data_choice\": \"delete\"'", self.iss)


class LifecycleEchoTests(unittest.TestCase):
    def test_choice_error_echo_is_bounded(self):
        with self.assertRaises(ValueError) as caught:
            lc.record_uninstall_data_choice("x" * 5000)
        self.assertLess(len(str(caught.exception)), 250)


if __name__ == "__main__":
    unittest.main()
