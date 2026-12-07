"""Installer Phase 5, slice B — update-feed gates.

Verifies the staging feed in docs/update-feed/ against this
branch's updater (core/health/updater_check.check), end to end
over a loopback server, with an ephemeral test keypair patched
into the pinned-key seam (the test_phase18_update pattern).
No test here touches the real pinned key or the offline release
seed: every signature is made with a fresh os.urandom(32) seed,
and one test pins that the real pinned key hex in
updater_verify.py is unchanged.

What this suite proves:
- the staging feed file parses, names the running version
  (6.3.0), and its bytes are canonical (sorted keys, tight
  separators) — the exact bytes a signature would cover;
- the staging feed as shipped (no updates.json.sig) is
  reported "untrusted" by check() — unsigned is untrusted,
  exactly as the README promises;
- the same bytes, signed with the TEST key, report
  "up_to_date";
- a tampered manifest, or a tampered signature, fails
  verification — check() never trusts a field before the
  signature verifies;
- a newer version needs url + sha256 (and a usable
  min_version) to be offered, per the feed contract;
- the rollout fields (rollout_pct / cohorts / revoked) are
  read from INSIDE the signed bytes: tampering with only
  rollout_pct breaks the signature, a 0% rollout is
  "not_offered", and an opted-in "early" cohort is offered
  despite a 0% rollout.

PHASE 5 FEED VERDICT (slice B)
-------------------------------
Ready:
- Staging feed (docs/update-feed/updates.json, 6.3.0,
  up-to-date) — parses, canonical bytes, needs no url/sha256
  for the up-to-date case.
- Feed contract — check() enforces url + 64-hex sha256 +
  usable min_version for a newer version, before offering it.
- Signature verification — Ed25519 detached .sig, verified
  BEFORE any manifest field is parsed; unsigned / missing /
  wrong / tampered all report "untrusted".
- Rollout fields — rollout_pct / cohorts / revoked(_versions)
  live inside the signed bytes and drive eligibility via
  rollout_eligible(); the stepped rollout the updates track
  locked (D-UPD-02: internal -> early -> 25/50/100%, >=48 h
  per step) is what this feed implements.
Blocked:
- Signing needs the offline release seed + the owner's
  publish step. The staging folder ships UNSIGNED (no
  updates.json.sig) by design; nothing may be copied to
  gh-pages until the .sig exists (README Step 0 go-live:
  a signed 6.3.0 up-to-date manifest published first).
- The update-zip step needs a rebase. scripts/build_update_zip.py
  does NOT exist on this branch (it lives on origin/main,
  updates track merge #5); this branch is off old main
  8820386. Rebase onto new main is owed before the release
  process can run end to end. The README records this.
- No live feed until the owner's Step 0 go-live publish.
  The feed the app reads (ththeaayur.github.io/VYUK/
  updates.json) is served from gh-pages, which this slice
  never touches.
Tension recorded, not resolved: the installer plan's
D-INST-11 says staged rollout deferred by default
("everyone gets it"), but the updates track's D-UPD-02
LOCKED the stepped rollout. This slice follows the locked
D-UPD-02; the feed-side cohort mechanism already exists
in the manifest fields — no new mechanism was built here.
"""

from __future__ import annotations

import base64
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import skill_signing  # noqa: E402
from core.health import updater_check  # noqa: E402
from core.health import updater_policy  # noqa: E402
from core.health import updater_verify as uv  # noqa: E402
from core.install_polish import update_manifest_bytes  # noqa: E402
from core.version import VERSION  # noqa: E402

TREE = Path(__file__).resolve().parents[1]
STAGING_FEED = TREE / "docs" / "update-feed" / "updates.json"
STAGING_DIR = TREE / "docs" / "update-feed"

# The pinned release public key hex (public by design — it is
# pinned in code). This test pins that it is unchanged; the real
# key must never be replaced by a test key.
PINNED_KEY_HEX = \
    "84f32c05e8ab1fa68edbf1312dcbe0ff29ecea9ee7226f133203a38c9f497191"
FAKE_ZIP_SHA = "a" * 64
FAKE_ZIP_URL = "https://github.com/Ththeaayur/VYUK/releases/download/v6.4.0/vyuk-update-6.4.0.zip"


class FeedServer:
    """Loopback server answering /updates.json and /updates.json.sig
    from a mutable mapping, so check() exercises its real fetch
    path (manifest + detached signature) with no network."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib name
                body = files.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self._srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self._srv.serve_forever,
                         daemon=True).start()

    def url(self) -> str:
        return (f"http://127.0.0.1:{self._srv.server_address[1]}"
                "/updates.json")

    def close(self):
        self._srv.shutdown()
        self._srv.server_close()


class Phase5FeedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        old_env = os.environ.get("NOVA_APP_ROOT")
        os.environ["NOVA_APP_ROOT"] = str(self.root)
        self.addCleanup(self._restore_env, old_env)
        # Ephemeral test keypair — never the real seed. The test
        # seam (updater_verify.py) reads PINNED_UPDATE_PUBLIC_KEY
        # fresh on every call, so patching the module attribute
        # is enough; check() itself is untouched.
        self.seed = os.urandom(32)
        self.pub = skill_signing.public_key_from_seed(self.seed)
        patcher = mock.patch.object(uv, "PINNED_UPDATE_PUBLIC_KEY",
                                    self.pub)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _restore_env(self, old):
        if old is None:
            os.environ.pop("NOVA_APP_ROOT", None)
        else:
            os.environ["NOVA_APP_ROOT"] = old

    def _serve(self, manifest_bytes: bytes,
               sig: bytes | None) -> FeedServer:
        files = {"/updates.json": manifest_bytes}
        if sig is not None:
            files["/updates.json.sig"] = base64.b64encode(sig)
        srv = FeedServer(files)
        self.addCleanup(srv.close)
        return srv

    def _sign(self, manifest_bytes: bytes) -> bytes:
        return skill_signing.sign_message(self.seed, manifest_bytes)

    def _check(self, srv: FeedServer) -> dict:
        return updater_check.check(feed_url=srv.url())

    # -- the staging feed file itself --------------------------------

    def test_staging_feed_file_validates(self):
        raw = STAGING_FEED.read_bytes()
        manifest = json.loads(raw.decode("utf-8"))
        self.assertIsInstance(manifest, dict)
        self.assertEqual(manifest.get("version"), VERSION)
        # Up-to-date case: no download URL or hash is required.
        self.assertNotIn("url", manifest)
        self.assertNotIn("sha256", manifest)
        # Canonical bytes: the signature covers exactly these.
        self.assertEqual(
            update_manifest_bytes(manifest), raw,
            "staging feed bytes are not canonical "
            "(sorted keys, tight separators)")

    def test_staging_feed_ships_unsigned(self):
        self.assertFalse((STAGING_DIR / "updates.json.sig").exists(),
                         "staging feed must ship WITHOUT a signature — "
                         "only the offline release seed can make one")

    def test_real_pinned_key_unchanged(self):
        text = (TREE / "core" / "health" / "updater_verify.py") \
            .read_text(encoding="utf-8")
        self.assertIn(PINNED_KEY_HEX, text,
                      "the real pinned release key must never be "
                      "replaced by a test key")
        self.assertEqual(uv.PINNED_UPDATE_PUBLIC_KEY, self.pub,
                         "test seam: patched key in force for this run")

    # -- the unsigned staging feed is untrusted -----------------------

    def test_staging_feed_unsigned_is_untrusted(self):
        srv = self._serve(STAGING_FEED.read_bytes(), sig=None)
        result = self._check(srv)
        self.assertEqual(result.get("state"), "untrusted", result)

    def test_staging_feed_signed_with_test_key_is_up_to_date(self):
        raw = STAGING_FEED.read_bytes()
        srv = self._serve(raw, sig=self._sign(raw))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "up_to_date", result)
        self.assertEqual(result.get("version"), VERSION)

    # -- tampering fails verification ---------------------------------

    def test_tampered_manifest_fails_verification(self):
        manifest = {"version": "6.3.0", "notes": "up to date"}
        signed = update_manifest_bytes(manifest)
        tampered = update_manifest_bytes(
            {"version": "6.3.1", "notes": "up to date"})
        srv = self._serve(tampered, sig=self._sign(signed))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "untrusted", result)

    def test_tampered_signature_fails_verification(self):
        raw = STAGING_FEED.read_bytes()
        sig = bytearray(self._sign(raw))
        sig[0] ^= 0x01
        srv = self._serve(raw, sig=bytes(sig))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "untrusted", result)

    def test_wrong_key_signature_fails_verification(self):
        raw = STAGING_FEED.read_bytes()
        other_seed = os.urandom(32)
        srv = self._serve(
            raw, sig=skill_signing.sign_message(other_seed, raw))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "untrusted", result)

    # -- the newer-version contract -----------------------------------

    def test_newer_version_without_url_and_sha_is_error(self):
        manifest = update_manifest_bytes(
            {"version": "6.4.0", "notes": "new"})
        srv = self._serve(manifest, sig=self._sign(manifest))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "error", result)
        self.assertIn("URL", result.get("message", ""))

    def test_newer_version_available_with_contract_fields(self):
        manifest = update_manifest_bytes({
            "version": "6.4.0", "url": FAKE_ZIP_URL,
            "sha256": FAKE_ZIP_SHA, "notes": "new",
            "min_version": "6.3.0"})
        srv = self._serve(manifest, sig=self._sign(manifest))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "available", result)
        self.assertEqual(result.get("version"), "6.4.0")
        self.assertEqual(result.get("url"), FAKE_ZIP_URL)
        self.assertEqual(result.get("sha256"), FAKE_ZIP_SHA)
        self.assertEqual(result.get("min_version"), "6.3.0")
        self.assertTrue(result.get("applies"))

    def test_newer_version_bad_sha_is_error(self):
        manifest = update_manifest_bytes({
            "version": "6.4.0", "url": FAKE_ZIP_URL,
            "sha256": "not-a-sha256", "notes": "new"})
        srv = self._serve(manifest, sig=self._sign(manifest))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "error", result)
        self.assertIn("sha256", result.get("message", ""))

    def test_newer_version_unusable_min_version_is_error(self):
        manifest = update_manifest_bytes({
            "version": "6.4.0", "url": FAKE_ZIP_URL,
            "sha256": FAKE_ZIP_SHA, "notes": "new",
            "min_version": "banana"})
        srv = self._serve(manifest, sig=self._sign(manifest))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "error", result)
        self.assertIn("min_version", result.get("message", ""))

    # -- rollout fields live inside the signed bytes ------------------

    def test_rollout_pct_zero_is_not_offered(self):
        manifest = update_manifest_bytes({
            "version": "6.4.0", "url": FAKE_ZIP_URL,
            "sha256": FAKE_ZIP_SHA, "notes": "new",
            "rollout_pct": 0})
        srv = self._serve(manifest, sig=self._sign(manifest))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "not_offered", result)
        self.assertEqual(result.get("rollout_pct"), 0)

    def test_rollout_pct_hundred_is_offered(self):
        manifest = update_manifest_bytes({
            "version": "6.4.0", "url": FAKE_ZIP_URL,
            "sha256": FAKE_ZIP_SHA, "notes": "new",
            "rollout_pct": 100})
        srv = self._serve(manifest, sig=self._sign(manifest))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "available", result)
        self.assertEqual(result.get("rollout_pct"), 100)

    def test_early_cohort_opted_in_is_offered_despite_zero_pct(self):
        manifest = update_manifest_bytes({
            "version": "6.4.0", "url": FAKE_ZIP_URL,
            "sha256": FAKE_ZIP_SHA, "notes": "new",
            "rollout_pct": 0, "cohorts": ["early"]})
        srv = self._serve(manifest, sig=self._sign(manifest))
        with mock.patch.object(updater_policy, "opted_in_cohorts",
                               return_value=["early"]):
            result = self._check(srv)
        self.assertEqual(result.get("state"), "available", result)
        self.assertEqual(result.get("cohort"), "early")

    def test_tampered_rollout_pct_fails_verification(self):
        # Only the rollout field changes; the signature is over
        # the original bytes. If rollout fields were read outside
        # the signed bytes, this would offer the update at 100%.
        signed = update_manifest_bytes({
            "version": "6.4.0", "url": FAKE_ZIP_URL,
            "sha256": FAKE_ZIP_SHA, "notes": "new",
            "rollout_pct": 0})
        tampered = update_manifest_bytes({
            "version": "6.4.0", "url": FAKE_ZIP_URL,
            "sha256": FAKE_ZIP_SHA, "notes": "new",
            "rollout_pct": 100})
        srv = self._serve(tampered, sig=self._sign(signed))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "untrusted", result)

    def test_revoked_running_version_is_revoked(self):
        manifest = update_manifest_bytes(
            {"version": "6.3.0", "notes": "pulled back",
             "revoked": True})
        srv = self._serve(manifest, sig=self._sign(manifest))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "revoked", result)
        self.assertEqual(result.get("version"), "6.3.0")

    def test_malformed_rollout_pct_is_error(self):
        manifest = update_manifest_bytes({
            "version": "6.4.0", "url": FAKE_ZIP_URL,
            "sha256": FAKE_ZIP_SHA, "notes": "new",
            "rollout_pct": 150})
        srv = self._serve(manifest, sig=self._sign(manifest))
        result = self._check(srv)
        self.assertEqual(result.get("state"), "error", result)
        self.assertIn("rollout_pct", result.get("message", ""))


if __name__ == "__main__":
    unittest.main()
