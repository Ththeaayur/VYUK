"""Updates Phase 5 — loopback end-to-end proof (V-U-01 on loopback)
+ key-rotation drill (U-16).

The chain, through the REAL code paths, against a signed loopback
feed (the test_phase18_update / Phase 1 pattern: an ephemeral
signing key patched into the pinned-key slots, a fake app root
behind the NOVA_APP_ROOT seam, no network beyond 127.0.0.1):

  build zip (scripts/build_update_zip.py --verify)
    -> verify (scripts/verify_update_zip.py, JSON record)
    -> manifest (build_update_manifest) signed by the REAL signer
       CLI (packaging/sign_manifest.py --allow-dev-key, dev seed)
    -> check() reports the new version available
    -> download_and_stage() stages it
    -> apply_staged() applies it (version file + changed files
       land, backup holds the old build)
    -> run_first_boot_gate() passes (the main.py hook, same call)
    -> rollback_to_previous() + apply_staged() restores old build

Plus the D-UPD-06 step-1 pipe proof (a signed 6.3.0 manifest
reports up_to_date) and the key-rotation drill: a feed signed
with a NEW keypair is distrusted by a build pinned to the OLD
key and trusted by a build pinned to the new one — and the
signer CLI refuses a non-pinned key without --allow-dev-key.

NOT proven here (said plainly, not assumed): the what's-new
display after apply (changelog work is a blocked follow-on —
see the Phase 5 note); the full Settings About card / Home
window render (sounddevice missing in this cell); anything on
real Windows (§7 V-U-01 is an owner step); building from a
real frozen tree (none exists here — the test trees are minimal
source-shaped trees, which is exactly what --tree accepts).
One behaviour the proof pins down: files the install manifest
does not cover (non-.py) are treated as user data and preserved
across apply AND rollback — only manifest-covered files swap.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import power_policy as power_policy_mod  # noqa: E402
from core import skill_signing  # noqa: E402
from core.health import integrity as integrity_mod  # noqa: E402
from core.health import updater as updater_mod  # noqa: E402
from core.health import updater_first_boot as first_boot_mod  # noqa: E402
from core.health import updater_rollback as rollback_mod  # noqa: E402
from core.health import updater_verify as uv  # noqa: E402
from core.health import integrity  # noqa: E402
from core.install_polish import (  # noqa: E402
    build_update_manifest, update_manifest_bytes)
from core.version import VERSION  # noqa: E402

OLD_VERSION = "6.3.0"
NEW_VERSION = "6.3.1"
NEW_VERSION_TEXT = 'VERSION = "6.3.1"\n'
OLD_VERSION_TEXT = 'VERSION = "6.3.0"\n'


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(manifest: dict) -> bytes:
    return json.dumps(manifest, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def _unmetered_policy() -> dict:
    """A positively-unmetered policy (the Phase 1 test shape)."""
    return {"power_source": "ac", "battery_pct": None,
            "charging": None, "metered": False,
            "throttle_watchers": False,
            "throttle_local_inference": False, "watcher_multiplier": 1,
            "local_inference_factor": 1.0, "pause_downloads": False,
            "pause_updates": False,
            "reason": "unmetered connection — downloads allowed"}


def _sign_tree(tree: Path, seed: bytes) -> None:
    """Write the tree's signed install manifest (+ .sig) into
    the tree — the ship-gate's job in production. Every
    shipped build carries one; apply_staged() refuses a staged
    tree without it, and --verify refuses a zip without it."""
    manifest = integrity_mod.build_manifest(tree)
    raw = integrity_mod.manifest_bytes(manifest)
    (tree / "install_manifest.json").write_bytes(raw)
    sig = skill_signing.sign_message(seed, raw)
    (tree / "install_manifest.json.sig").write_text(
        base64.b64encode(sig).decode("ascii") + "\n",
        encoding="utf-8")


class _FeedServer:
    """A loopback feed: /updates.json (+ .sig) and the zip."""

    def __init__(self):
        self.routes: dict[str, bytes] = {}
        self._srv: http.server.HTTPServer | None = None

    def start(self) -> str:
        routes = self.routes

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = routes.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type",
                                 "application/octet-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        self._srv = srv
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def stop(self):
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None


class Phase5EndToEndTests(unittest.TestCase):
    """V-U-01 on loopback + D-UPD-06 pipe proof + U-16 drill."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="updates_phase5_e2e_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tmp_path = Path(self.tmp)
        # Old install: the fake app root check()/apply() act on.
        self.old_root = self.tmp_path / "old-pkg"
        (self.old_root / "core").mkdir(parents=True)
        (self.old_root / "core" / "__init__.py").write_text(
            "", encoding="utf-8")
        (self.old_root / "core" / "version.py").write_text(
            OLD_VERSION_TEXT, encoding="utf-8")
        (self.old_root / "core" / "hello.py").write_text(
            'TEXT = "old"\n', encoding="utf-8")
        (self.old_root / "data").mkdir(parents=True)
        # New tree: what the builder zips (a minimal source-shaped
        # tree — same shape the release machine feeds it, minus the
        # thousands of real files).
        self.new_tree = self.tmp_path / "new-tree"
        (self.new_tree / "core").mkdir(parents=True)
        (self.new_tree / "core" / "__init__.py").write_text(
            "", encoding="utf-8")
        (self.new_tree / "core" / "version.py").write_text(
            NEW_VERSION_TEXT, encoding="utf-8")
        (self.new_tree / "core" / "hello.py").write_text(
            'TEXT = "new"\n', encoding="utf-8")
        (self.new_tree / "core" / "new_feature.py").write_text(
            "# shipped in 6.3.1\n", encoding="utf-8")
        old_env = os.environ.get("NOVA_APP_ROOT")
        os.environ["NOVA_APP_ROOT"] = str(self.old_root)
        self.addCleanup(self._restore_env, old_env)
        self.assertEqual(VERSION, OLD_VERSION,
                         "this proof assumes the tree is 6.3.0")
        self.seed = os.urandom(32)
        self.pub = skill_signing.public_key_from_seed(self.seed)
        _sign_tree(self.old_root, self.seed)
        _sign_tree(self.new_tree, self.seed)
        for mod in (uv, integrity):
            patcher = mock.patch.object(
                mod, "PINNED_UPDATE_PUBLIC_KEY", self.pub)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch.object(
            power_policy_mod, "current_policy",
            lambda: _unmetered_policy())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.feed = _FeedServer()
        self.addCleanup(self.feed.stop)
        self.base_url = self.feed.start()

    def _restore_env(self, old):
        if old is None:
            os.environ.pop("NOVA_APP_ROOT", None)
        else:
            os.environ["NOVA_APP_ROOT"] = old

    # ------------------------------------------------------- helpers

    def _run(self, argv, *, env_extra=None):
        """Run a real CLI from the tree root; return (rc, stdout,
        stderr)."""
        env = dict(os.environ)
        if env_extra:
            env.update(env_extra)
        proc = subprocess.run(
            [sys.executable] + argv, cwd=str(ROOT), env=env,
            capture_output=True, text=True, timeout=120)
        return proc.returncode, proc.stdout, proc.stderr

    def _build_and_verify_zip(self):
        """Builder + verifier CLIs; returns (zip_path, sha256)."""
        out_dir = self.tmp_path / "out"
        out_dir.mkdir(exist_ok=True)
        rc, out, err = self._run([
            "scripts/build_update_zip.py",
            "--tree", str(self.new_tree),
            "--version", NEW_VERSION,
            "--out", str(out_dir),
            "--url", f"{self.base_url}/vyuk-update.zip",
            "--verify", "--public-key", self.pub.hex()])
        self.assertEqual(rc, 0, f"builder refused: {err}")
        summary = json.loads(out)
        zip_path = Path(summary["zip"])
        self.assertTrue(zip_path.is_file())
        self.assertEqual(summary["version"], NEW_VERSION)
        sha = summary["sha256"]
        record_path = self.tmp_path / "verify-record.json"
        rc, out, err = self._run([
            "scripts/verify_update_zip.py",
            "--zip", str(zip_path),
            "--version", NEW_VERSION,
            "--public-key", self.pub.hex(),
            "--record-out", str(record_path)])
        self.assertEqual(rc, 0, f"verifier refused: {out} {err}")
        record = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertTrue(record["ok"])
        self.assertEqual(record["version"], NEW_VERSION)
        self.assertEqual(record["sha256"], sha)
        return zip_path, sha

    def _serve_signed_manifest(self, manifest: dict):
        """Write the canonical manifest, sign it with the REAL
        signer CLI (dev seed, --allow-dev-key), serve it + .sig.
        Returns the feed URL."""
        raw = update_manifest_bytes(manifest)
        manifest_path = self.tmp_path / "updates.json"
        manifest_path.write_bytes(raw)
        rc, out, err = self._run(
            ["packaging/sign_manifest.py", str(manifest_path),
             "--allow-dev-key"],
            env_extra={"VYUK_UPDATE_SIGNING_SEED": self.seed.hex()})
        self.assertEqual(rc, 0, f"signer refused: {err}")
        self.assertIn("DEV-ONLY", out)
        sig_path = self.tmp_path / "updates.json.sig"
        self.assertTrue(sig_path.is_file())
        self.feed.routes["/updates.json"] = raw
        self.feed.routes["/updates.json.sig"] = sig_path.read_bytes()
        return f"{self.base_url}/updates.json"

    # ------------------------------------------------------- tests

    def test_end_to_end_check_download_apply_gate_rollback(self):
        """V-U-01 on loopback: the whole chain, then back."""
        zip_path, sha = self._build_and_verify_zip()
        self.feed.routes["/vyuk-update.zip"] = zip_path.read_bytes()
        manifest = build_update_manifest(
            NEW_VERSION, url=f"{self.base_url}/vyuk-update.zip",
            sha256=sha, notes="Loopback proof release.")
        feed_url = self._serve_signed_manifest(manifest)

        result = updater_mod.check(feed_url)
        self.assertEqual(result.get("state"), "available",
                         f"check said: {result}")
        self.assertEqual(result.get("version"), NEW_VERSION)

        staged = updater_mod.download_and_stage(result)
        self.assertEqual(staged.get("state"), "staged",
                         f"staging said: {staged}")

        applied = updater_mod.apply_staged()
        self.assertEqual(applied.get("state"), "applied",
                         f"apply said: {applied}")
        self.assertEqual(
            (self.old_root / "core" / "version.py").read_text(
                encoding="utf-8"), NEW_VERSION_TEXT)
        self.assertEqual(
            (self.old_root / "core" / "hello.py").read_text(
                encoding="utf-8"), 'TEXT = "new"\n')
        self.assertEqual(
            (self.old_root / "core" / "new_feature.py").read_text(
                encoding="utf-8"), "# shipped in 6.3.1\n")
        backups = list((self.old_root / "data" / "update_backup"
                        ).iterdir())
        self.assertEqual(len(backups), 1)
        self.assertEqual(
            (backups[0] / "core" / "version.py").read_text(
                encoding="utf-8"), OLD_VERSION_TEXT)

        gate = first_boot_mod.run_first_boot_gate(applied)
        self.assertEqual(gate.get("state"), "ok",
                         f"first-boot gate said: {gate}")

        # A real restart reloads the process with the NEW build's
        # VERSION constant; this single process still carries
        # 6.3.0, and rollback_available() only offers a backup
        # strictly OLDER than the running build. Simulate the
        # restart for the rollback module only (the perform side
        # reads the live version file, per Phase 4).
        with mock.patch.object(rollback_mod, "VERSION", NEW_VERSION):
            rollback = updater_mod.rollback_to_previous(
                reason="user_requested")
            self.assertEqual(rollback.get("state"),
                             "rollback_pending",
                             f"rollback said: {rollback}")
            applied_back = updater_mod.apply_staged()
        # _perform_rollback's success state IS "rolled_back":
        # the backup was restored and verified (version 6.3.0).
        self.assertEqual(applied_back.get("state"), "rolled_back",
                         f"rollback apply said: {applied_back}")
        self.assertEqual(applied_back.get("version"), OLD_VERSION)
        self.assertEqual(
            (self.old_root / "core" / "version.py").read_text(
                encoding="utf-8"), OLD_VERSION_TEXT)
        self.assertEqual(
            (self.old_root / "core" / "hello.py").read_text(
                encoding="utf-8"), 'TEXT = "old"\n')
        self.assertFalse(
            (self.old_root / "core" / "new_feature.py").exists(),
            "rollback must remove files the new build owned")

    def test_signed_current_manifest_reports_up_to_date(self):
        """D-UPD-06 step 1 on loopback: the pipe proof."""
        feed_url = self._serve_signed_manifest(
            build_update_manifest(
                OLD_VERSION,
                notes="VYUK 6.3.0 is the current release."))
        result = updater_mod.check(feed_url)
        self.assertEqual(result.get("state"), "up_to_date",
                         f"check said: {result}")

    def test_key_rotation_drill(self):
        """U-16 on loopback: a feed signed with a NEW keypair is
        distrusted by a build pinned to the OLD key and trusted
        by a build pinned to the new one. Real key untouched —
        both keys are ephemeral dev keys."""
        # 1) Generate a fresh keypair with the real CLI.
        rc, out, err = self._run(
            ["packaging/sign_manifest.py", "--generate-keypair"])
        self.assertEqual(rc, 0, f"generate failed: {err}")
        seed_m = re.search(r"seed \(hex, 32 bytes[^:]*: ([0-9a-f]{64})",
                           out)
        pub_m = re.search(r"public key \(hex[^:]*: ([0-9a-f]{64})",
                          out)
        self.assertIsNotNone(seed_m, f"no seed in output: {out}")
        self.assertIsNotNone(pub_m, f"no public key in output: {out}")
        new_seed = bytes.fromhex(seed_m.group(1))
        new_pub = bytes.fromhex(pub_m.group(1))
        self.assertEqual(
            skill_signing.public_key_from_seed(new_seed), new_pub)
        # 2) The signer CLI refuses the new key WITHOUT
        # --allow-dev-key (it is not the pinned release key).
        manifest_path = self.tmp_path / "updates.json"
        manifest_path.write_bytes(update_manifest_bytes(
            build_update_manifest(OLD_VERSION, notes="drill")))
        seed_file = self.tmp_path / "drill-seed.hex"
        seed_file.write_text(seed_m.group(1), encoding="utf-8")
        rc, out, err = self._run(
            ["packaging/sign_manifest.py", str(manifest_path),
             "--seed-file", str(seed_file)])
        self.assertEqual(rc, 2, "wrong-key sign must be refused")
        self.assertIn("REFUSED", err)
        # 3) With --allow-dev-key it signs; the OLD-pinned build
        # distrusts it, the NEW-pinned build trusts it.
        rc, out, err = self._run(
            ["packaging/sign_manifest.py", str(manifest_path),
             "--seed-file", str(seed_file), "--allow-dev-key"])
        self.assertEqual(rc, 0, f"dev sign failed: {err}")
        self.feed.routes["/updates.json"] = \
            manifest_path.read_bytes()
        self.feed.routes["/updates.json.sig"] = \
            (self.tmp_path / "updates.json.sig").read_bytes()
        feed_url = f"{self.base_url}/updates.json"
        old_result = updater_mod.check(feed_url)
        self.assertEqual(old_result.get("state"), "untrusted",
                         f"old pin must distrust: {old_result}")
        with mock.patch.object(uv, "PINNED_UPDATE_PUBLIC_KEY",
                               new_pub):
            with mock.patch.object(
                    integrity, "PINNED_UPDATE_PUBLIC_KEY", new_pub):
                new_result = updater_mod.check(feed_url)
        self.assertEqual(new_result.get("state"), "up_to_date",
                         f"new pin must trust: {new_result}")
        # 4) The drill feed's signature is over the exact bytes
        # the new build read — tampering breaks it.
        self.feed.routes["/updates.json"] = _canonical(
            build_update_manifest(OLD_VERSION, notes="tampered"))
        with mock.patch.object(uv, "PINNED_UPDATE_PUBLIC_KEY",
                               new_pub):
            tampered = updater_mod.check(feed_url)
        self.assertEqual(tampered.get("state"), "untrusted")


if __name__ == "__main__":
    unittest.main()
