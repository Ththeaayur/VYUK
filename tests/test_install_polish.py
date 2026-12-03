"""Install polish (commercial Phase 2) — SmartScreen copy, Lite-pack
first-run progress, and the signed update feed.

Covers, without Qt and without Windows:
- the feed URL is the GitHub Pages URL, the config default agrees,
  and the updater's transport accepts it;
- describe_pack_progress() / upgrade_line() are honest about bytes
  (real counts only, unknown totals said so, Lite keeps working
  while a bigger brain downloads);
- model_path() serves a downloaded bigger brain over the bundled
  Lite copy, and the bundled Lite remains the floor while the
  download has not landed (the pre-Phase-2 behaviour silently
  shadowed every upgrade);
- packaging/sign_manifest.py signs exact bytes that verify under
  the updater's verifier, and refuses a non-pinned key for a
  release feed;
- updater.check() reads a signed feed over loopback end to end
  (up to date on 6.3.0, available on 6.3.1);
- the installer shows the SmartScreen note (InfoBeforeFile) and
  ships it; the note, the user doc and the canonical copy agree;
- the Lite-pack staging gate (installer/check_lite_pack.py)
  passes a complete staged pack and fails a holey one.

No test here touches the release signing key: every signature
is made with a fresh ephemeral os.urandom(32) seed. No test
publishes anything: the loopback feed server binds 127.0.0.1
only, and the staging feed file ships unsigned by design (the
.offline seed is the owner's — see docs/update-feed/README.md).
"""

import base64
import dataclasses
import http.server
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

TREE = Path(__file__).resolve().parent.parent
if str(TREE) not in sys.path:
    sys.path.insert(0, str(TREE))

from core import config_spec  # noqa: E402
from core import install_polish as ip  # noqa: E402
from core import skill_signing  # noqa: E402
from core.health import updater as updater_mod  # noqa: E402
from core.health import updater_verify as uv  # noqa: E402
from core.model_tiers import MODEL_TIERS  # noqa: E402
from core.version import VERSION  # noqa: E402

FEED_URL = "https://ththeaayur.github.io/VYUK/updates.json"


def _sparse(path: Path, size: int) -> None:
    """A file of `size` bytes that costs ~nothing on disk (sparse:
    seek to the last byte and write one zero). Size checks read
    stat, never content — except the optional SHA check, which
    reads zeros and fails honestly."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as fh:
        if size > 0:
            fh.seek(size - 1)
            fh.write(b"\0")


def _progress(**overrides):
    """A pack_progress()-shaped dict: ears done, voice
    downloading, brain waiting — the fresh-install middle."""
    base = {
        "stages": [
            {"stage": "ears", "state": "done", "done_bytes": 500_000_000,
             "total_bytes": 500_000_000, "pct": 100.0, "ready": True,
             "error": None, "via": "huggingface.co"},
            {"stage": "voice", "state": "downloading",
             "done_bytes": 812_000_000, "total_bytes": 2_500_000_000,
             "pct": 32.5, "ready": False, "error": None,
             "via": "huggingface.co"},
            {"stage": "brain", "state": "waiting", "done_bytes": 0,
             "total_bytes": None, "pct": None, "ready": False,
             "error": None, "via": None},
        ],
        "current_stage": "voice",
        "overall_pct": 45.0,
        "overall_done_bytes": 1_312_000_000,
        "overall_total_bytes": 3_000_000_000,
        "ready": {"ears": True, "voice": False, "brain": False},
        "complete": False,
        "state": "downloading",
        "last_error": None,
        "last_failed_at": None,
        "last_served_by": "huggingface.co",
    }
    base.update(overrides)
    return base


class FeedUrlTests(unittest.TestCase):
    def test_feed_url_is_the_pages_url(self):
        self.assertEqual(ip.UPDATE_FEED_URL, FEED_URL)
        self.assertEqual(ip.UPDATE_FEED_HOST, "ththeaayur.github.io")

    def test_config_default_is_the_feed_url(self):
        field = next(f for f in dataclasses.fields(config_spec.ConfigSpec)
                     if f.name == "update_feed_url")
        self.assertEqual(field.default, FEED_URL)
        self.assertEqual(field.metadata.get("env"), "UPDATE_FEED_URL")

    def test_transport_accepts_the_feed_url(self):
        from core.health.updater_transport import _transport_error
        self.assertIsNone(_transport_error(FEED_URL))
        self.assertIsNotNone(_transport_error(
            "http://ththeaayur.github.io/VYUK/updates.json"))

    def test_check_with_no_url_is_no_feed(self):
        self.assertEqual(updater_mod.check(feed_url="")["state"], "no_feed")


class ProgressTextTests(unittest.TestCase):
    def test_format_bytes_matches_local_assets(self):
        from core.voice.local_assets_diagnose_pack import (
            format_bytes as la_format_bytes)
        for value in (0, 999, 1000, 812_000_000, 2_500_000_000,
                      1_100_000_000, 3_300_000_000):
            self.assertEqual(ip.format_bytes(value),
                             la_format_bytes(value), value)

    def test_downloading_stage_shows_real_bytes(self):
        desc = ip.describe_pack_progress(_progress())
        self.assertIn("812 MB of 2.5 GB (32%)",
                      " ".join(desc["stage_lines"]))
        self.assertIn("Overall: 1.3 GB of 3 GB (45%)",
                      desc["overall_line"] or "")
        self.assertIn("Setting VYUK up", desc["headline"])
        self.assertIn("Working now: Listening (speech recognition).",
                      desc["works_now"])

    def test_unknown_total_is_said_so_not_invented(self):
        progress = _progress()
        progress["stages"][2] = {
            "stage": "brain", "state": "downloading",
            "done_bytes": 400_000_000, "total_bytes": None, "pct": None,
            "ready": False, "error": None, "via": None}
        progress["overall_total_bytes"] = None
        progress["overall_pct"] = None
        desc = ip.describe_pack_progress(progress)
        brain = [ln for ln in desc["stage_lines"]
                 if ln.startswith("Brain:")][0]
        self.assertIn("400 MB so far (total size not known yet)", brain)
        self.assertNotIn("%", brain)
        self.assertIn("total size not known yet",
                      desc["overall_line"] or "")

    def test_complete_and_paused_and_failed(self):
        done = _progress(complete=True, state="complete",
                         ready={"ears": True, "voice": True, "brain": True})
        done["stages"] = [{**s, "state": "done", "pct": 100.0,
                           "ready": True} for s in done["stages"]]
        self.assertEqual(
            ip.describe_pack_progress(done)["headline"],
            "VYUK is fully set up.")
        paused = _progress(state="paused")
        paused["stages"][1]["state"] = "paused"
        desc = ip.describe_pack_progress(paused)
        self.assertIn("Setup paused", desc["headline"])
        self.assertIn("Paused — 812 MB kept", " ".join(desc["stage_lines"]))
        failed = _progress(state="failed", last_error="network unreachable")
        self.assertIn("network unreachable",
                      ip.describe_pack_progress(failed)["headline"])

    def test_upgrade_line_lite_bundled_bigger_ram(self):
        line = ip.upgrade_line(bundled_tier="lite", ram_tier="balanced",
                               downloaded_tier=None)
        self.assertIn("Balanced brain (2.5 GB)", line)
        self.assertIn("Lite brain keeps working", line)
        line = ip.upgrade_line(bundled_tier="lite", ram_tier="quality",
                               downloaded_tier="quality")
        self.assertIn("Large brain (5.0 GB) is downloaded", line)
        self.assertIn("next local connect", line)
        # No bundled pack, or a PC that only qualifies for Lite:
        # nothing to offer, never a guess.
        self.assertIsNone(ip.upgrade_line(
            bundled_tier=None, ram_tier="balanced", downloaded_tier=None))
        self.assertIsNone(ip.upgrade_line(
            bundled_tier="lite", ram_tier="lite", downloaded_tier=None))
        self.assertIsNone(ip.upgrade_line(
            bundled_tier="balanced", ram_tier="quality",
            downloaded_tier=None))

    def test_describe_carries_upgrade_line(self):
        desc = ip.describe_pack_progress(
            _progress(), bundled_tier="lite", ram_tier="balanced",
            downloaded_tier=None)
        self.assertIn("Balanced brain", desc["upgrade_line"] or "")

    def test_tier_of_filename(self):
        self.assertEqual(ip.tier_of_filename("Qwen3-1.7B-Q4_K_M.gguf"),
                         "lite")
        self.assertEqual(
            ip.tier_of_filename("Qwen3-4B-Instruct-2507-Q4_K_M.gguf"),
            "balanced")
        self.assertIsNone(ip.tier_of_filename("custom-model.gguf"))


class UpdateManifestTests(unittest.TestCase):
    def test_manifest_shape_for_current_version(self):
        manifest = ip.build_update_manifest(
            VERSION, notes="VYUK 6.3.0 is the current release.")
        self.assertEqual(manifest["version"], VERSION)
        self.assertNotIn("url", manifest)
        self.assertNotIn("sha256", manifest)

    def test_manifest_bytes_are_canonical(self):
        manifest = ip.build_update_manifest(
            "6.3.1", url="https://example.invalid/v.zip",
            sha256="0" * 64, notes="n")
        raw = ip.update_manifest_bytes(manifest)
        self.assertEqual(json.loads(raw.decode("utf-8")), manifest)
        self.assertEqual(raw, json.dumps(
            manifest, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True).encode("utf-8"))

    def test_staging_feed_file_matches_current_version(self):
        feed_path = TREE / "docs" / "update-feed" / "updates.json"
        self.assertTrue(feed_path.is_file())
        manifest = json.loads(feed_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest.get("version"), VERSION)
        # The stored bytes ARE the canonical bytes the signature
        # will cover — a re-canonicalisation must not move them.
        self.assertEqual(feed_path.read_bytes(),
                         ip.update_manifest_bytes(manifest))
        # Unsigned by design until the release machine signs it
        # with the offline seed: if a .sig ever appears, it must
        # verify against the pinned key — never silently trusted.
        sig_path = Path(str(feed_path) + ".sig")
        self.assertTrue((TREE / "docs" / "update-feed" / "README.md")
                        .is_file())
        if sig_path.is_file():
            sig = base64.b64decode(sig_path.read_text(
                encoding="utf-8").strip())
            self.assertTrue(uv._ed25519_verify(
                uv.PINNED_UPDATE_PUBLIC_KEY,
                feed_path.read_bytes(), sig))


class SignManifestTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="install_polish_sign_"))
        self.script = TREE / "packaging" / "sign_manifest.py"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run_cli(self, *args, env=None):
        run_env = dict(os.environ)
        run_env.pop("VYUK_UPDATE_SIGNING_SEED", None)
        if env:
            run_env.update(env)
        return subprocess.run(
            [sys.executable, str(self.script), *args],
            capture_output=True, text=True, timeout=120,
            cwd=str(TREE), env=run_env)

    def test_sign_round_trips_under_updater_verifier(self):
        # Loaded by file path, NOT `import packaging.sign_manifest`:
        # pytest itself imports the PyPI `packaging` library, so the
        # bare package name would resolve there instead of the tree.
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "vyuk_sign_manifest", str(self.script))
        signer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(signer)
        manifest = self.tmp / "updates.json"
        manifest.write_bytes(ip.update_manifest_bytes(
            ip.build_update_manifest("6.3.1", url="https://x.invalid/v.zip",
                                     sha256="0" * 64, notes="n")))
        seed = os.urandom(32)
        sig_path = signer.write_signature(manifest, seed)
        self.assertEqual(sig_path, Path(str(manifest) + ".sig"))
        sig = base64.b64decode(sig_path.read_text(
            encoding="utf-8").strip())
        self.assertEqual(len(sig), 64)
        self.assertTrue(uv._ed25519_verify(
            signer.public_key_from_seed(seed), manifest.read_bytes(), sig))
        # And NOT against the pinned release key: an ephemeral
        # dev key is dev-only by construction.
        self.assertFalse(uv._ed25519_verify(
            uv.PINNED_UPDATE_PUBLIC_KEY, manifest.read_bytes(), sig))

    def test_cli_refuses_a_non_pinned_key(self):
        manifest = self.tmp / "updates.json"
        manifest.write_bytes(b'{"version": "6.3.1"}')
        seed_file = self.tmp / "seed.hex"
        seed_file.write_text(os.urandom(32).hex(), encoding="utf-8")
        proc = self._run_cli(str(manifest), "--seed-file", str(seed_file))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("REFUSED", proc.stdout + proc.stderr)
        self.assertFalse(Path(str(manifest) + ".sig").exists())

    def test_cli_dev_key_writes_with_a_dev_only_warning(self):
        manifest = self.tmp / "updates.json"
        manifest.write_bytes(b'{"version": "6.3.1"}')
        seed = os.urandom(32)
        seed_file = self.tmp / "seed.hex"
        seed_file.write_text(seed.hex(), encoding="utf-8")
        proc = self._run_cli(str(manifest), "--seed-file", str(seed_file),
                             "--allow-dev-key")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("DEV-ONLY", proc.stdout + proc.stderr)
        sig = base64.b64decode(Path(str(manifest) + ".sig").read_text(
            encoding="utf-8").strip())
        self.assertTrue(uv._ed25519_verify(
            skill_signing.public_key_from_seed(seed),
            manifest.read_bytes(), sig))

    def test_cli_generate_keypair_writes_nothing(self):
        proc = self._run_cli("--generate-keypair")
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"public key \(hex[^)]*\): [0-9a-f]{64}")
        self.assertEqual(list(self.tmp.iterdir()), [])


class UpdaterCheckLoopbackTests(unittest.TestCase):
    """check() against a signed feed served on 127.0.0.1 — the
    same loopback pattern test_loophole_batch6.py uses."""

    def _serve(self, manifest_bytes: bytes, signature: bytes | None):
        blob = {"manifest": manifest_bytes, "sig": signature}

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path.endswith(".sig"):
                    if blob["sig"] is None:
                        self.send_response(404)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain")
                    self.end_headers()
                    self.wfile.write(base64.b64encode(blob["sig"]))
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(blob["manifest"])

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def test_check_up_to_date_and_available(self):
        seed = os.urandom(32)
        pub = skill_signing.public_key_from_seed(seed)
        orig = uv.PINNED_UPDATE_PUBLIC_KEY
        uv.PINNED_UPDATE_PUBLIC_KEY = pub
        try:
            current = ip.update_manifest_bytes(
                ip.build_update_manifest(VERSION, notes="current"))
            sig = skill_signing.sign_message(seed, current)
            srv = self._serve(current, sig)
            try:
                url = (f"http://127.0.0.1:{srv.server_address[1]}"
                       "/updates.json")
                res = updater_mod.check(feed_url=url)
                self.assertEqual(res.get("state"), "up_to_date", res)
            finally:
                srv.shutdown()
                srv.server_close()
            newer = ip.update_manifest_bytes(ip.build_update_manifest(
                "6.3.1", url="https://github.com/x/v.zip",
                sha256="a" * 64, notes="new"))
            sig2 = skill_signing.sign_message(seed, newer)
            srv = self._serve(newer, sig2)
            try:
                url = (f"http://127.0.0.1:{srv.server_address[1]}"
                       "/updates.json")
                res = updater_mod.check(feed_url=url)
                self.assertEqual(res.get("state"), "available", res)
                self.assertEqual(res.get("version"), "6.3.1")
                self.assertEqual(res.get("sha256"), "a" * 64)
            finally:
                srv.shutdown()
                srv.server_close()
        finally:
            uv.PINNED_UPDATE_PUBLIC_KEY = orig

    def test_check_untrusted_without_signature(self):
        manifest = ip.update_manifest_bytes(
            ip.build_update_manifest("6.3.1", url="https://x.invalid/v.zip",
                                     sha256="a" * 64, notes="n"))
        srv = self._serve(manifest, None)
        try:
            url = (f"http://127.0.0.1:{srv.server_address[1]}"
                   "/updates.json")
            res = updater_mod.check(feed_url=url)
            self.assertEqual(res.get("state"), "untrusted", res)
        finally:
            srv.shutdown()
            srv.server_close()


class SmartScreenTests(unittest.TestCase):
    def test_note_file_matches_canonical_copy(self):
        note = TREE / "installer" / "smartscreen-note.txt"
        self.assertTrue(note.is_file())
        self.assertEqual(note.read_text(encoding="utf-8"),
                         ip.smartscreen_note_text())

    def test_iss_shows_the_note_and_ships_it(self):
        iss = (TREE / "installer" / "vyuk.iss").read_text(encoding="utf-8")
        self.assertIn("InfoBeforeFile=smartscreen-note.txt", iss)
        self.assertIn('Source: "smartscreen-note.txt"; DestDir: "{app}"', iss)

    def test_doc_and_note_agree_on_the_clicks(self):
        doc = (TREE / "docs" / "installing-vyuk.md").read_text(
            encoding="utf-8")
        self.assertIn(ip.SMARTSCREEN_TITLE, doc)
        self.assertIn(ip.SMARTSCREEN_CLICK_PHRASE, doc)
        self.assertIn(ip.INSTALLER_FILENAME, doc)
        self.assertIn(ip.UPDATE_FEED_URL, doc)
        self.assertIn("Unknown publisher", doc)


class LitePackCheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="install_polish_lite_"))

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _stage_full_pack(self, assets: Path):
        _sparse(assets / "models" / "Qwen3-1.7B-Q4_K_M.gguf", 1_100_000_000)
        _sparse(assets / "voices" / "kokoro" / "kokoro-v1.0.onnx", 2_000_000)
        _sparse(assets / "voices" / "kokoro" / "voices-v1.0.bin", 200_000)
        _sparse(assets / "voices" / "en_US-amy-medium.onnx", 60_000_000)
        (assets / "voices" / "en_US-amy-medium.onnx.json").parent.mkdir(
            parents=True, exist_ok=True)
        (assets / "voices" / "en_US-amy-medium.onnx.json").write_text(
            "{}", encoding="utf-8")
        _sparse(assets / "voices" / "vosk" / "vosk-model-small-en-us-0.15"
                / "am" / "final.mdl", 60_000_000)
        _sparse(assets / "whisper" / "model.bin", 100_000_000)
        return assets

    def test_missing_assets_dir_fails(self):
        import installer.check_lite_pack as clp
        ok, lines, _total = clp.check_lite_pack(self.tmp / "nope")
        self.assertFalse(ok)
        self.assertTrue(any("MISSING" in ln for ln in lines))

    def test_holey_pack_fails_and_full_pack_passes(self):
        import installer.check_lite_pack as clp
        assets = self.tmp / "assets"
        (assets / "models").mkdir(parents=True)
        ok, _lines, _total = clp.check_lite_pack(assets)
        self.assertFalse(ok)
        self._stage_full_pack(assets)
        ok, lines, total = clp.check_lite_pack(assets)
        self.assertTrue(ok, lines)
        self.assertLess(total, ip.MAX_INSTALLER_ASSET_BYTES)
        self.assertIn("Total staged Lite pack:", " ".join(lines))

    def test_without_whisper_passes_without_snapshot(self):
        import installer.check_lite_pack as clp
        assets = self.tmp / "assets"
        self._stage_full_pack(assets)
        # Remove the staged Whisper snapshot: the release leaves
        # Whisper to first-run download so the installer fits.
        import shutil
        shutil.rmtree(assets / "whisper", ignore_errors=True)
        ok, _lines, _total = clp.check_lite_pack(assets)
        self.assertFalse(ok, "default check must still demand Whisper")
        ok, lines, total = clp.check_lite_pack(assets,
                                               without_whisper=True)
        self.assertTrue(ok, lines)
        self.assertLess(total, ip.MAX_INSTALLER_ASSET_BYTES)
        self.assertTrue(any("SKIPPED: whisper" in ln for ln in lines))

    def test_gguf_sha_mismatch_fails_when_verified(self):
        import installer.check_lite_pack as clp
        assets = self._stage_full_pack(self.tmp / "assets")
        ok, _lines, _total = clp.check_lite_pack(assets, verify_sha=True)
        # Sparse zeros are not the pinned Qwen3 release.
        self.assertFalse(ok)

    def test_cli_require_exits_nonzero_on_holey_pack(self):
        assets = self.tmp / "assets"
        (assets / "models").mkdir(parents=True)
        proc = subprocess.run(
            [sys.executable, str(TREE / "installer" / "check_lite_pack.py"),
             "--assets-dir", str(assets), "--require"],
            capture_output=True, text=True, timeout=120, cwd=str(TREE))
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("FAIL", proc.stdout + proc.stderr)

    def test_lite_pack_floors_match_readiness_floors(self):
        from core.voice.local_assets_kokoro import (
            MIN_KOKORO_MODEL_BYTES, MIN_KOKORO_VOICES_BYTES)
        from core.voice.local_assets_piperwake import (
            MIN_PIPER_VOICE_BYTES, MIN_WAKE_MODEL_BYTES)
        from core.voice.local_assets_whisper import MIN_WHISPER_BYTES
        floors = dict((rel, floor) for rel, floor, _k in ip.LITE_PACK_FILES)
        self.assertEqual(
            floors["voices/kokoro/kokoro-v1.0.onnx"], MIN_KOKORO_MODEL_BYTES)
        self.assertEqual(
            floors["voices/kokoro/voices-v1.0.bin"], MIN_KOKORO_VOICES_BYTES)
        self.assertEqual(
            floors["voices/en_US-amy-medium.onnx"], MIN_PIPER_VOICE_BYTES)
        self.assertEqual(
            floors["voices/vosk/vosk-model-small-en-us-0.15"],
            MIN_WAKE_MODEL_BYTES)
        self.assertEqual(floors["whisper"], MIN_WHISPER_BYTES)
        self.assertEqual(floors["models/Qwen3-1.7B-Q4_K_M.gguf"],
                         1_000_000_000)


class ModelPathUpgradeTests(unittest.TestCase):
    """A downloaded bigger brain must serve over the bundled Lite
    copy; the bundled Lite stays the floor while it has not
    landed. Uses sparse files (stat sizes, no disk cost)."""

    def setUp(self):
        from core import config as cfg_mod
        from core.voice import local_assets_model as lam
        self._cfg_mod = cfg_mod
        self._lam = lam
        self.tmp = Path(tempfile.mkdtemp(prefix="install_polish_model_"))
        self.data_dir = self.tmp / "data"
        self.models_dir = self.data_dir / "models"
        self.models_dir.mkdir(parents=True)
        self.assets_dir = self.tmp / "assets"
        (self.assets_dir / "models").mkdir(parents=True)
        _sparse(self.assets_dir / "models" / "Qwen3-1.7B-Q4_K_M.gguf",
                1_100_000_000)
        self._saved = (lam.DATA_DIR, lam.MODELS_DIR,
                       cfg_mod.config.local_model_file,
                       os.environ.get("LOCAL_MODEL_FILE"),
                       os.environ.get("NOVA_ASSETS_DIR"))
        lam.DATA_DIR = self.data_dir
        lam.MODELS_DIR = self.models_dir
        os.environ["NOVA_ASSETS_DIR"] = str(self.assets_dir)
        os.environ.pop("LOCAL_MODEL_FILE", None)
        cfg_mod.config.local_model_file = \
            "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"

    def tearDown(self):
        import shutil
        from core import config as cfg_mod
        lam = self._lam
        lam.DATA_DIR, lam.MODELS_DIR, saved_model_file, saved_env, \
            saved_assets = self._saved
        cfg_mod.config.local_model_file = saved_model_file
        if saved_env is None:
            os.environ.pop("LOCAL_MODEL_FILE", None)
        else:
            os.environ["LOCAL_MODEL_FILE"] = saved_env
        if saved_assets is None:
            os.environ.pop("NOVA_ASSETS_DIR", None)
        else:
            os.environ["NOVA_ASSETS_DIR"] = saved_assets
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_bundled_lite_is_the_floor(self):
        lam = self._lam
        self.assertEqual(lam.model_path(),
                         self.assets_dir / "models"
                         / "Qwen3-1.7B-Q4_K_M.gguf")
        self.assertTrue(lam.model_is_bundled())

    def test_downloaded_balanced_serves_over_bundled_lite(self):
        lam = self._lam
        _sparse(self.models_dir / "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
                2_500_000_000)
        self.assertEqual(lam.model_path(),
                         self.models_dir
                         / "Qwen3-4B-Instruct-2507-Q4_K_M.gguf")
        self.assertFalse(lam.model_is_bundled())

    def test_partial_download_does_not_shadow_bundled_lite(self):
        lam = self._lam
        _sparse(self.models_dir / "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
                100_000)
        self.assertEqual(lam.model_path(),
                         self.assets_dir / "models"
                         / "Qwen3-1.7B-Q4_K_M.gguf")


if __name__ == "__main__":
    unittest.main()
