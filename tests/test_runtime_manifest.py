"""G10: the runtime manifest (installer/runtime_manifest.json) is the
single list of required frozen-bundle files. The workflow gate reads it;
these tests keep the manifest itself honest so a typo in it cannot pass
a build that is missing a file, or fail a build that is fine.

Stdlib only. Run: python -m unittest tests.test_runtime_manifest -v
"""

import json
import re
import unittest
from pathlib import Path

TREE_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_PATH = TREE_ROOT / "installer" / "runtime_manifest.json"

VERIFY_METHODS = ("exists", "sha256", "glob", "dir")
STATUS_VALUES = ("verified", "pending-staging", "convention")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _load_manifest():
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


class TestRuntimeManifestShape(unittest.TestCase):
    def test_manifest_is_valid_json_with_entries(self):
        manifest = _load_manifest()
        self.assertEqual(manifest["version"], 1)
        self.assertTrue(manifest["entries"],
                        "manifest must list at least one runtime file")
        self.assertIn("forbidden", manifest)

    def test_every_entry_has_path_and_verify_method(self):
        manifest = _load_manifest()
        for entry in manifest["entries"]:
            with self.subTest(path=entry.get("path")):
                self.assertIn("path", entry)
                self.assertIn("verify", entry)
                self.assertIn(entry["verify"], VERIFY_METHODS)
                self.assertIn("status", entry)
                self.assertIn(entry["status"], STATUS_VALUES)
                self.assertIn("source", entry)
                self.assertTrue(entry["source"],
                                "every entry must say what stages it")

    def test_no_duplicate_paths(self):
        manifest = _load_manifest()
        paths = [entry["path"] for entry in manifest["entries"]]
        self.assertEqual(len(paths), len(set(paths)),
                         "duplicate manifest paths: %s" % sorted(
                             p for p in paths if paths.count(p) > 1))

    def test_paths_are_relative_forward_slash_frozen_paths(self):
        manifest = _load_manifest()
        for entry in manifest["entries"]:
            path = entry["path"]
            with self.subTest(path=path):
                self.assertFalse(Path(path).is_absolute(),
                                 "manifest paths must be relative to "
                                 "dist\\vyuk")
                self.assertNotIn("\\", path,
                                 "use forward slashes in manifest paths; "
                                 "the PowerShell gate joins them")
                self.assertNotIn("..", Path(path).parts,
                                 "manifest paths must stay under dist\\vyuk")

    def test_sha256_entries_carry_a_64_hex_pin(self):
        manifest = _load_manifest()
        sha_entries = [e for e in manifest["entries"]
                       if e["verify"] == "sha256"]
        self.assertTrue(sha_entries,
                        "Whisper + Kokoro must be sha256-pinned")
        for entry in sha_entries:
            with self.subTest(path=entry["path"]):
                self.assertIn("sha256", entry)
                self.assertRegex(entry["sha256"], _SHA256_RE)
                self.assertIn("min_bytes", entry)

    def test_glob_entries_carry_a_min_count(self):
        manifest = _load_manifest()
        for entry in manifest["entries"]:
            if entry["verify"] == "glob":
                with self.subTest(path=entry["path"]):
                    self.assertIn("*", entry["path"])
                    self.assertIn("min_count", entry)
                    self.assertGreaterEqual(entry["min_count"], 1)

    def test_min_bytes_is_positive_when_present(self):
        manifest = _load_manifest()
        for entry in manifest["entries"]:
            if "min_bytes" in entry:
                with self.subTest(path=entry["path"]):
                    self.assertGreater(entry["min_bytes"], 0)

    def test_forbidden_entries_have_path_and_reason(self):
        manifest = _load_manifest()
        self.assertTrue(manifest["forbidden"])
        for entry in manifest["forbidden"]:
            with self.subTest(path=entry.get("path")):
                self.assertIn("path", entry)
                self.assertTrue(entry.get("reason"))


class TestRuntimeManifestCoverage(unittest.TestCase):
    """The load-bearing families the audit named must all be present —
    a family silently dropped from the manifest is the G10 failure
    all over again."""

    def _paths(self):
        return {e["path"] for e in _load_manifest()["entries"]}

    def test_llama_dlls(self):
        paths = self._paths()
        for name in ("llama.dll", "ggml.dll", "ggml-base.dll",
                     "ggml-cpu.dll", "mtmd.dll"):
            self.assertIn("_internal/llama_cpp/lib/" + name, paths)

    def test_whisper_and_kokoro(self):
        paths = self._paths()
        self.assertIn("assets/whisper/model.bin", paths)
        self.assertIn("assets/voices/kokoro/kokoro-v1.0.onnx", paths)
        self.assertIn("assets/voices/kokoro/voices-v1.0.bin", paths)

    def test_tesseract_and_tessdata(self):
        paths = self._paths()
        self.assertIn("assets/ocr/tesseract.exe", paths)
        self.assertIn("assets/ocr/tessdata/eng.traineddata", paths)
        self.assertIn("assets/ocr/tessdata/hin.traineddata", paths)

    def test_g4_g5_g6(self):
        paths = self._paths()
        self.assertIn("_internal/_sounddevice_data/portaudio-binaries/"
                      "libportaudio64bit.dll", paths)
        for name in ("libvosk.dll", "libwinpthread-1.dll",
                     "libstdc++-6.dll", "libgcc_s_seh-1.dll"):
            self.assertIn("_internal/vosk/" + name, paths)
        self.assertIn("_internal/playwright/driver/node.exe", paths)
        self.assertIn("_internal/playwright/driver/package/cli.js", paths)

    def test_g7_extension_and_g8_reflex(self):
        paths = self._paths()
        self.assertIn("browser_extension/extension_ids.json", paths)
        self.assertIn("browser_extension/icons/icon128.png", paths)
        self.assertIn("assets/reflex_clicker.html", paths)

    def test_g9_onnxruntime_ctranslate2_av(self):
        paths = self._paths()
        self.assertIn("_internal/onnxruntime/capi/onnxruntime.dll", paths)
        self.assertIn("_internal/ctranslate2/ctranslate2.dll", paths)
        self.assertTrue(any(p.startswith("_internal/av.libs/avcodec-")
                            and p.endswith(".dll") for p in paths),
                        "one av DLL (avcodec glob) must be listed")

    def test_oauth_codes_and_slim_forbidden_gguf(self):
        manifest = _load_manifest()
        paths = self._paths()
        self.assertIn("_internal/vyuk_oauth_codes.json", paths)
        forbidden = {e["path"] for e in manifest["forbidden"]}
        self.assertIn("assets/models/Qwen3-1.7B-Q4_K_M.gguf", forbidden)

    def test_no_pending_staging_entries_remain(self):
        manifest = _load_manifest()
        pending = [e["path"] for e in manifest["entries"]
                   if e["status"] == "pending-staging"]
        self.assertEqual(pending, [])
        by_path = {e["path"]: e["status"] for e in manifest["entries"]}
        for path in ("_internal/python/LICENSE.txt",
                     "_internal/python/python.exe",
                     "_internal/python/python312.dll",
                     "_internal/python/python312.zip"):
            self.assertEqual(by_path[path], "verified")


if __name__ == "__main__":
    unittest.main()
