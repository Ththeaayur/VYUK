"""Phase 18 §6b — update safety, end to end (D-DIST-2).

The installer plan's G1: corrupt an update and the old version
still opens. test_gateB already covers apply/rollback with a
directly-staged tree; this file covers the DOWNLOAD leg and the
full loop — check-shaped info -> download -> stage -> apply ->
new version live -> rollback -> old version back — over a
loopback server, against a fake app root (NOVA_APP_ROOT seam),
with an ephemeral signing key patched into the pinned-key slots
(the test_install_polish / test_gateB pattern; no test touches
the release key).
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import power_policy as power_policy_mod  # noqa: E402
from core import skill_signing  # noqa: E402
from core.health import integrity  # noqa: E402
from core.health import updater as updater_mod  # noqa: E402
from core.health import updater_apply  # noqa: E402
from core.health import updater_rollback  # noqa: E402
from core.health import updater_stage  # noqa: E402
from core.health import updater_verify as uv  # noqa: E402

NEW_VERSION = "6.4.0"
# The fake root pretends to be an older install (6.2.0) than the
# running tree (6.3.0): rollback_available() only offers a backup
# whose version.py reads strictly OLDER than the running build,
# so a fake root at 6.3.0 could never roll back in this harness
# (the test_gateB pattern stages 6.4.0 over a live 6.3.0 and
# never exercises the rollback leg).
OLD_VERSION_TEXT = 'VERSION = "6.2.0"\n'
NEW_VERSION_TEXT = 'VERSION = "6.4.0"\n'


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sign(seed: bytes, message: bytes):
    pub = skill_signing.public_key_from_seed(seed)
    return pub, skill_signing.sign_message(seed, message)


def _build_zip(*, sign: bool = True, seed: bytes | None = None,
               version_text: str = NEW_VERSION_TEXT) -> bytes:
    """A release zip: core/version.py + signed install manifest.
    The manifest covers *.py files only, so it lists exactly
    core/version.py; the manifest files themselves are excluded
    by the builder."""
    manifest = {"format": 1,
                "files": {"core/version.py": _sha_bytes(
                    version_text.encode("utf-8"))}}
    manifest_bytes = json.dumps(manifest, sort_keys=True,
                                separators=(",", ":")).encode("utf-8")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("core/version.py", version_text)
        zf.writestr("install_manifest.json", manifest_bytes)
        if sign:
            assert seed is not None
            _, sig = _sign(seed, manifest_bytes)
            zf.writestr("install_manifest.json.sig",
                        base64.b64encode(sig).decode("ascii"))
    return buf.getvalue()


def _unmetered_policy() -> dict:
    """A positively-unmetered policy (the test_gateC shape).
    Updates Phase 3: download_and_stage() refuses on an UNKNOWN
    metered state unless acknowledged, and this Linux cell has
    no metered detector (always unknown) — these tests declare
    an unmetered connection instead of relying on the old
    fails-open."""
    return {"power_source": "ac", "battery_pct": None,
            "charging": None, "metered": False,
            "throttle_watchers": False,
            "throttle_local_inference": False, "watcher_multiplier": 1,
            "local_inference_factor": 1.0, "pause_downloads": False,
            "pause_updates": False,
            "reason": "unmetered connection — downloads allowed"}


class UpdateSafetyTests(unittest.TestCase):
    """The full loop over loopback, against a fake app root."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="phase18_update_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp) / "pkg"
        (self.root / "core").mkdir(parents=True)
        (self.root / "core" / "version.py").write_text(
            OLD_VERSION_TEXT, encoding="utf-8")
        (self.root / "data").mkdir(parents=True)
        old_env = os.environ.get("NOVA_APP_ROOT")
        os.environ["NOVA_APP_ROOT"] = str(self.root)
        self.addCleanup(self._restore_env, old_env)
        self.seed = os.urandom(32)
        self.pub = skill_signing.public_key_from_seed(self.seed)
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

    def _restore_env(self, old):
        if old is None:
            os.environ.pop("NOVA_APP_ROOT", None)
        else:
            os.environ["NOVA_APP_ROOT"] = old

    def _serve(self, payload: bytes):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)
        return srv

    def _info(self, zip_bytes: bytes, url: str, *,
              sha256: str | None = None):
        return {"version": NEW_VERSION, "url": url,
                "sha256": sha256 or _sha_bytes(zip_bytes),
                "notes": "test"}

    def _live_version(self) -> str | None:
        path = self.root / "core" / "version.py"
        return path.read_text(encoding="utf-8") \
            if path.is_file() else None

    def test_good_update_end_to_end_then_rollback(self):
        zip_bytes = _build_zip(sign=True, seed=self.seed)
        srv = self._serve(zip_bytes)
        url = (f"http://127.0.0.1:{srv.server_address[1]}"
               "/vyuk-update.zip")
        staged = updater_stage.download_and_stage(
            self._info(zip_bytes, url))
        self.assertEqual(staged.get("state"), "staged", staged)
        applied = updater_apply.apply_staged()
        self.assertEqual(applied.get("state"), "applied", applied)
        self.assertEqual(self._live_version(), NEW_VERSION_TEXT)
        # The new version opens (the version file is the live one).
        rollback = updater_rollback.rollback_to_previous()
        self.assertEqual(rollback.get("state"), "rollback_pending",
                         rollback)
        # The restore runs at the next startup's apply — and
        # reports "rolled_back" (the _perform_rollback state),
        # not "applied".
        restored = updater_apply.apply_staged()
        self.assertEqual(restored.get("state"), "rolled_back",
                         restored)
        self.assertEqual(self._live_version(), OLD_VERSION_TEXT)

    def test_corrupt_download_sha_mismatch_is_deleted(self):
        zip_bytes = _build_zip(sign=True, seed=self.seed)
        srv = self._serve(zip_bytes)
        url = (f"http://127.0.0.1:{srv.server_address[1]}"
               "/vyuk-update.zip")
        res = updater_stage.download_and_stage(
            self._info(zip_bytes, url, sha256="0" * 64))
        self.assertEqual(res.get("state"), "integrity", res)
        download_dir = self.root / "data" / "update_staging" \
            / "download"
        leftovers = [p for p in download_dir.rglob("*")
                     if p.is_file()] if download_dir.is_dir() else []
        self.assertEqual(leftovers, [])
        self.assertFalse(
            (self.root / "data" / "update_staging"
             / "staged.json").is_file())
        self.assertEqual(self._live_version(), OLD_VERSION_TEXT)

    def test_truncated_zip_with_matching_sha_is_refused(self):
        zip_bytes = _build_zip(sign=True, seed=self.seed)
        truncated = zip_bytes[: len(zip_bytes) // 2]
        srv = self._serve(truncated)
        url = (f"http://127.0.0.1:{srv.server_address[1]}"
               "/vyuk-update.zip")
        res = updater_stage.download_and_stage(
            self._info(truncated, url))
        self.assertEqual(res.get("state"), "error", res)
        self.assertFalse(
            (self.root / "data" / "update_staging"
             / "staged.json").is_file())
        self.assertEqual(self._live_version(), OLD_VERSION_TEXT)

    def test_tampered_staged_tree_is_refused_before_apply(self):
        zip_bytes = _build_zip(sign=True, seed=self.seed)
        srv = self._serve(zip_bytes)
        url = (f"http://127.0.0.1:{srv.server_address[1]}"
               "/vyuk-update.zip")
        staged = updater_stage.download_and_stage(
            self._info(zip_bytes, url))
        self.assertEqual(staged.get("state"), "staged", staged)
        tree = self.root / "data" / "update_staging" / NEW_VERSION
        (tree / "core" / "version.py").write_text(
            'VERSION = "9.9.9-tampered"\n', encoding="utf-8")
        applied = updater_apply.apply_staged()
        self.assertEqual(applied.get("state"), "rolled_back", applied)
        self.assertEqual(self._live_version(), OLD_VERSION_TEXT)

    def test_unsigned_manifest_is_refused_before_apply(self):
        zip_bytes = _build_zip(sign=False)
        srv = self._serve(zip_bytes)
        url = (f"http://127.0.0.1:{srv.server_address[1]}"
               "/vyuk-update.zip")
        staged = updater_stage.download_and_stage(
            self._info(zip_bytes, url))
        self.assertEqual(staged.get("state"), "staged", staged)
        applied = updater_apply.apply_staged()
        self.assertEqual(applied.get("state"), "rolled_back", applied)
        self.assertEqual(self._live_version(), OLD_VERSION_TEXT)


if __name__ == "__main__":
    unittest.main()
