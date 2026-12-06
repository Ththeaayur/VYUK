"""Mac Phase 7, Group C — updater (Mac design) + uninstaller +
frozen autostart argv.

Everything here runs against FAKE .app bundles in tmp (no real
Mac is available): the staged bundle is built the way the real
release zip would carry it (one VYUK.app, Info.plist version,
signed install_manifest.json at the bundle root), the installed
bundle lives in a fake /Applications, and the data dir is a tmp
dir standing in for ~/Library/Application Support/VYUK/data.

The staged manifests carry REAL Ed25519 signatures made by a
test-only RFC 8032 signer built on the updater's own primitives
(the test_gateB.py pattern), with core.integrity's pinned key
monkeypatched to the test keypair.

What is asserted, per the group brief:
* stage / verify / swap / rollback against a fake .app bundle;
* data/ preserved byte-for-byte through a swap, and never
  touched except on the explicit delete-my-data choice;
* credential paths refused whole at stage AND at apply;
* version-last ordering (Info.plist verified before the move;
  a staged bundle reporting the wrong version never lands);
* uninstaller choice default-keep (PF-24);
* frozen autostart argv + plist validity against the real .app
  layout (sys.executable inside Contents/MacOS).
"""

import base64
import hashlib
import json
import os
import plistlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from core.health import integrity
from core.health import updater
from core.health import updater_mac
from core.health import updater_stage
from core.health import uninstaller_mac
from core import power_policy as power_policy_mod
from core import presence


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


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _test_sign(seed: bytes, message: bytes):
    """RFC 8032 signing with the updater's own primitives
    (test-only; no product code signs). Returns (public_key,
    signature). Copied from tests/test_gateB.py."""
    h = hashlib.sha512(seed).digest()
    a_bytes = bytearray(h[:32])
    a_bytes[0] &= 248
    a_bytes[31] &= 127
    a_bytes[31] |= 64
    a = int.from_bytes(a_bytes, "little")
    pub = updater._ed_encode(updater._ed_mul(updater._ED_BASE, a))
    r = int.from_bytes(
        hashlib.sha512(h[32:] + message).digest(), "little") % updater._ED_L
    enc_r = updater._ed_encode(updater._ed_mul(updater._ED_BASE, r))
    k = int.from_bytes(
        hashlib.sha512(enc_r + pub + message).digest(),
        "little") % updater._ED_L
    s = (r + k * a) % updater._ED_L
    return pub, enc_r + s.to_bytes(32, "little")


TEST_SEED = bytes(range(32))

OLD_VERSION = "6.3.0"  # == core.version.VERSION in this tree
NEW_VERSION = "6.4.0"

# The payload .py files every fake bundle carries (so the signed
# install manifest has something to cover — see the module
# docstring note on *.py-only manifest coverage).
PAYLOAD_PY = {
    "Contents/Resources/app.py": "APP = 1\n",
    "Contents/MacOS/_internal/core/version.py": None,  # per-version
}


def _write_bundle(bundle: Path, version: str, binary=b"fake-vyuk-binary\n",
                  extra_files=None, manifest=True, sign=True,
                  plist_version=None):
    """Builds a fake .app bundle at `bundle` reporting `version`.
    Returns the test public key when the manifest was signed.
    `extra_files` is {bundle-rel: bytes} added on top of the
    standard payload. `plist_version` overrides the Info.plist
    version (to build a bundle that LIES about its version)."""
    (bundle / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
    (bundle / "Contents" / "Resources").mkdir(parents=True, exist_ok=True)
    (bundle / "Contents" / "MacOS" / "vyuk").write_bytes(binary)
    info = {"CFBundleExecutable": "vyuk",
            "CFBundleShortVersionString":
                version if plist_version is None else plist_version,
            "CFBundleIdentifier": "com.vyuk",
            "CFBundleName": "VYUK"}
    with open(bundle / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump(info, fh)
    py_files = dict(PAYLOAD_PY)
    py_files["Contents/MacOS/_internal/core/version.py"] = \
        f'VERSION = "{version}"\n'
    for rel, text in py_files.items():
        path = bundle / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for rel, data in (extra_files or {}).items():
        path = bundle / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes)
                         else data.encode("utf-8"))
    pub = None
    if manifest:
        files = {}
        for path in sorted(bundle.rglob("*.py")):
            rel = path.relative_to(bundle).as_posix()
            files[rel] = _sha_bytes(path.read_bytes())
        manifest_bytes = json.dumps(
            {"format": 1, "files": files}, indent=2).encode("utf-8")
        (bundle / "install_manifest.json").write_bytes(manifest_bytes)
        if sign:
            pub, sig = _test_sign(TEST_SEED, manifest_bytes)
            (bundle / "install_manifest.json.sig").write_text(
                base64.b64encode(sig).decode("ascii"), encoding="utf-8")
        else:
            # A manifest whose signature can never verify.
            (bundle / "install_manifest.json.sig").write_text(
                base64.b64encode(b"\x00" * 64).decode("ascii"),
                encoding="utf-8")
    return pub


def _bundle_inventory(bundle: Path) -> dict:
    inventory = {}
    for path in bundle.rglob("*"):
        if path.is_file():
            inventory[path.relative_to(bundle).as_posix()] = \
                _sha_bytes(path.read_bytes())
    return inventory


def _zip_bundle(bundle: Path, zip_path: Path, top_entries=None):
    """Zips `bundle` (with its top-level dir name) into
    `zip_path`. `top_entries` is {arcname: bytes} for extra
    top-level entries (e.g. a second .app, __MACOSX/ junk)."""
    parent = bundle.parent
    with zipfile.ZipFile(zip_path, "w") as zf:
        for path in sorted(bundle.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(parent).as_posix())
        for arcname, data in (top_entries or {}).items():
            zf.writestr(arcname, data)


class _FakeRunner:
    """A launchctl / uninstall-runner stand-in: records argv,
    returns rc 0 unless told to fail."""

    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def __call__(self, argv):
        self.calls.append(list(argv))
        return mock.Mock(returncode=1 if self.fail else 0, stderr="")


class MacUpdaterCase(unittest.TestCase):
    """Fake-bundle stage/swap/rollback tests."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="macupd_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        # Fake install location + fake frozen data dir.
        self.apps = self.root / "Applications"
        self.apps.mkdir()
        self.data_dir = self.root / "vyuk-data"
        self.data_dir.mkdir()
        # User data that must survive every updater operation.
        (self.data_dir / "assistant.db").write_bytes(b"DB-BYTES-1\n")
        (self.data_dir / "notes.txt").write_text("keep me\n")
        # The installed (old) bundle.
        self.old_bundle = self.apps / "VYUK.app"
        self.test_pub = _write_bundle(self.old_bundle, OLD_VERSION)
        self._patch_test_key(self.test_pub)
        patcher = mock.patch.object(
            power_policy_mod, "current_policy",
            lambda: _unmetered_policy())
        patcher.start()
        self.addCleanup(patcher.stop)
        # A new bundle + its release zip, for stage tests.
        self.new_bundle_src = self.root / "new-src" / "VYUK.app"
        self.new_bundle_src.parent.mkdir(parents=True)
        self.new_pub = _write_bundle(self.new_bundle_src, NEW_VERSION)
        self.zip_path = self.root / "vyuk-6.4.0.zip"
        _zip_bundle(self.new_bundle_src, self.zip_path)
        self.zip_sha = _sha_bytes(self.zip_path.read_bytes())

    def _patch_test_key(self, pub):
        patcher = mock.patch.object(
            integrity, "PINNED_UPDATE_PUBLIC_KEY", pub)
        patcher.start()
        self.addCleanup(patcher.stop)

    # -- fixture helpers ------------------------------------------------

    def _stage_new(self, bundle_src=None, version=NEW_VERSION):
        """Stages `bundle_src` by hand (no download): builds the
        staged tree + marker exactly as download_and_stage_mac
        would, and returns the marker."""
        src = bundle_src or self.new_bundle_src
        staged = (self.data_dir / "update_staging" / version
                  / "VYUK.app")
        staged.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, staged)
        inventory = _bundle_inventory(staged)
        marker = {"version": version, "sha256": self.zip_sha,
                  "notes": "", "min_version": None,
                  "staged_at": "2026-12-04T00:00:00+00:00",
                  "files": inventory, "bundle": "VYUK.app",
                  "kind": "mac-app"}
        marker_path = self.data_dir / "update_staging" / "staged.json"
        marker_path.write_text(json.dumps(marker, indent=2),
                               encoding="utf-8")
        return marker

    def _fake_download(self, url, dest, **_kwargs):
        # Mirrors _download_resumable's contract: the dest dir
        # exists, the file lands, None means success. **_kwargs
        # absorbs the Phase 3 optional params (on_progress,
        # version) that the real downloader accepts.
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.zip_path, dest)
        return None

    def _copy_zip(self, zip_path):
        """A _download_resumable stand-in that "downloads"
        `zip_path` (mkdirs the dest dir first, like the real
        downloader). **_kwargs absorbs the Phase 3 optional
        params (on_progress, version)."""
        def _fake(url, dest, **_kwargs):
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(zip_path, dest)
            return None
        return _fake

    def _data_bytes(self):
        return {
            "assistant.db": (self.data_dir / "assistant.db").read_bytes(),
            "notes.txt": (self.data_dir / "notes.txt").read_bytes(),
        }

    # -- stage ----------------------------------------------------------

    def test_stage_happy_path(self):
        info = {"version": NEW_VERSION,
                "url": "http://127.0.0.1:9/vyuk-6.4.0.zip",
                "sha256": self.zip_sha, "notes": "new build"}
        with mock.patch.object(updater_stage, "_download_resumable",
                              self._fake_download):
            result = updater_mac.download_and_stage_mac(
                info, data_dir=self.data_dir)
        self.assertEqual(result["state"], "staged")
        self.assertEqual(result["version"], NEW_VERSION)
        staged = (self.data_dir / "update_staging" / NEW_VERSION
                  / "VYUK.app")
        self.assertTrue((staged / "Contents" / "Info.plist").is_file())
        marker = json.loads(
            (self.data_dir / "update_staging"
             / "staged.json").read_text(encoding="utf-8"))
        self.assertEqual(marker["bundle"], "VYUK.app")
        self.assertEqual(marker["kind"], "mac-app")
        self.assertIn("Contents/MacOS/vyuk", marker["files"])
        pending = updater_mac.pending_update_mac(
            data_dir=self.data_dir)
        self.assertEqual(pending["version"], NEW_VERSION)
        self.assertEqual(pending["bundle"], "VYUK.app")
        # Staging touched no live file and no user data.
        self.assertEqual(
            updater_mac._bundle_version(self.old_bundle), OLD_VERSION)
        self.assertEqual(self._data_bytes(),
                         {"assistant.db": b"DB-BYTES-1\n",
                          "notes.txt": b"keep me\n"})

    def test_stage_hash_mismatch_deletes_download(self):
        info = {"version": NEW_VERSION,
                "url": "http://127.0.0.1:9/vyuk-6.4.0.zip",
                "sha256": "0" * 64, "notes": ""}
        with mock.patch.object(updater_stage, "_download_resumable",
                              self._fake_download):
            result = updater_mac.download_and_stage_mac(
                info, data_dir=self.data_dir)
        self.assertEqual(result["state"], "integrity")
        download = (self.data_dir / "update_staging" / "download"
                    / f"nova-update-{NEW_VERSION}.zip")
        self.assertFalse(download.exists())
        self.assertIsNone(updater_mac.pending_update_mac(
            data_dir=self.data_dir))

    def test_stage_refuses_zip_without_app(self):
        bad_zip = self.root / "noapp.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("README.txt", "hello\n")
        info = {"version": NEW_VERSION,
                "url": "http://127.0.0.1:9/x.zip",
                "sha256": _sha_bytes(bad_zip.read_bytes())}
        with mock.patch.object(updater_stage, "_download_resumable",
                              self._copy_zip(bad_zip)):
            result = updater_mac.download_and_stage_mac(
                info, data_dir=self.data_dir)
        self.assertEqual(result["state"], "error")
        self.assertIn("no .app bundle", result["message"])
        self.assertIsNone(updater_mac.pending_update_mac(
            data_dir=self.data_dir))

    def test_stage_refuses_zip_with_two_apps(self):
        other = self.root / "other-src" / "Other.app"
        _write_bundle(other, NEW_VERSION)
        bad_zip = self.root / "twoapp.zip"
        _zip_bundle(self.new_bundle_src, bad_zip)
        with zipfile.ZipFile(bad_zip, "a") as zf:
            for path in sorted(other.rglob("*")):
                if path.is_file():
                    zf.write(path,
                             path.relative_to(other.parent).as_posix())
        info = {"version": NEW_VERSION,
                "url": "http://127.0.0.1:9/x.zip",
                "sha256": _sha_bytes(bad_zip.read_bytes())}
        with mock.patch.object(updater_stage, "_download_resumable",
                              self._copy_zip(bad_zip)):
            result = updater_mac.download_and_stage_mac(
                info, data_dir=self.data_dir)
        self.assertEqual(result["state"], "error")
        self.assertIn("more than one", result["message"])

    def test_stage_refuses_credential_path_whole(self):
        evil_src = self.root / "evil-src" / "VYUK.app"
        _write_bundle(evil_src, NEW_VERSION,
                      extra_files={".env": "STOLEN=1\n"})
        evil_zip = self.root / "evil.zip"
        _zip_bundle(evil_src, evil_zip)
        info = {"version": NEW_VERSION,
                "url": "http://127.0.0.1:9/x.zip",
                "sha256": _sha_bytes(evil_zip.read_bytes())}
        with mock.patch.object(updater_stage, "_download_resumable",
                              self._copy_zip(evil_zip)):
            result = updater_mac.download_and_stage_mac(
                info, data_dir=self.data_dir)
        self.assertEqual(result["state"], "error")
        self.assertIn("protected", result["message"])
        self.assertIsNone(updater_mac.pending_update_mac(
            data_dir=self.data_dir))
        # Nothing of the evil bundle was staged: no marker, no
        # bundle dir. (The empty version dir may remain — the
        # Windows extractor leaves the same empty dir behind on
        # a refused zip; it is inert and the next stage of that
        # version removes it first.)
        self.assertFalse(
            (self.data_dir / "update_staging" / "staged.json").exists())
        self.assertFalse(
            (self.data_dir / "update_staging" / NEW_VERSION
             / "VYUK.app").exists())

    def test_stage_refuses_data_dir_in_bundle(self):
        evil_src = self.root / "datasrc" / "VYUK.app"
        _write_bundle(evil_src, NEW_VERSION,
                      extra_files={"data/assistant.db": "USER-DATA\n"})
        evil_zip = self.root / "data.zip"
        _zip_bundle(evil_src, evil_zip)
        info = {"version": NEW_VERSION,
                "url": "http://127.0.0.1:9/x.zip",
                "sha256": _sha_bytes(evil_zip.read_bytes())}
        with mock.patch.object(updater_stage, "_download_resumable",
                              self._copy_zip(evil_zip)):
            result = updater_mac.download_and_stage_mac(
                info, data_dir=self.data_dir)
        self.assertEqual(result["state"], "error")
        self.assertIsNone(updater_mac.pending_update_mac(
            data_dir=self.data_dir))

    def test_stage_ignores_macosx_and_ds_store(self):
        junk_zip = self.root / "junk.zip"
        _zip_bundle(self.new_bundle_src, junk_zip, top_entries={
            "__MACOSX/VYUK.app/._Info.plist": b"junk",
            "VYUK.app/.DS_Store": b"junk",
            "README.txt": "release notes\n",
        })
        info = {"version": NEW_VERSION,
                "url": "http://127.0.0.1:9/x.zip",
                "sha256": _sha_bytes(junk_zip.read_bytes())}
        with mock.patch.object(updater_stage, "_download_resumable",
                              self._copy_zip(junk_zip)):
            result = updater_mac.download_and_stage_mac(
                info, data_dir=self.data_dir)
        self.assertEqual(result["state"], "staged")
        staged = (self.data_dir / "update_staging" / NEW_VERSION
                  / "VYUK.app")
        self.assertFalse((staged / ".DS_Store").exists())
        self.assertFalse(
            (self.data_dir / "update_staging" / NEW_VERSION
             / "__MACOSX").exists())

    def test_stage_refuses_plaintext_non_loopback_url(self):
        info = {"version": NEW_VERSION,
                "url": "http://example.com/vyuk-6.4.0.zip",
                "sha256": self.zip_sha}
        with mock.patch.object(updater_stage, "_download_resumable",
                              self._fake_download):
            result = updater_mac.download_and_stage_mac(
                info, data_dir=self.data_dir)
        self.assertEqual(result["state"], "error")
        self.assertIn("plaintext HTTP", result["message"])

    # -- apply ----------------------------------------------------------

    def test_apply_swaps_bundles_and_preserves_data(self):
        self._patch_test_key(self.new_pub)
        self._stage_new()
        before = self._data_bytes()
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "applied")
        self.assertEqual(result["from"], OLD_VERSION)
        self.assertEqual(result["to"], NEW_VERSION)
        self.assertEqual(result["relaunch_bundle"],
                         str(self.apps / "VYUK.app"))
        # New bundle in place, reporting the new version.
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            NEW_VERSION)
        # Old bundle in backup, reporting the old version.
        backup = (self.data_dir / "update_backup" / OLD_VERSION
                  / "VYUK.app")
        self.assertTrue(backup.is_dir())
        self.assertEqual(updater_mac._bundle_version(backup), OLD_VERSION)
        # User data untouched, byte-for-byte; staging + journal gone.
        self.assertEqual(self._data_bytes(), before)
        self.assertFalse((self.data_dir / "update_staging").exists())
        self.assertFalse(
            (self.data_dir / "update_apply.json").exists())
        # Applied record written.
        applied = json.loads(
            (self.data_dir / "update_applied.json").read_text(
                encoding="utf-8"))
        self.assertEqual(applied["to"], NEW_VERSION)
        # (Rollback availability against the 6.3.0 backup is not
        # asserted here: the running VERSION in this test process
        # IS 6.3.0, so a 6.3.0 backup is not "older" — the scan's
        # version honesty is covered by
        # test_rollback_available_scans_backups.)

    def test_apply_tampered_staging_is_refused(self):
        self._patch_test_key(self.new_pub)
        self._stage_new()
        staged_binary = (self.data_dir / "update_staging" / NEW_VERSION
                         / "VYUK.app" / "Contents" / "MacOS" / "vyuk")
        staged_binary.write_bytes(b"tampered\n")
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "rolled_back")
        self.assertIn("no longer matches its hash", result["reason"])
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            OLD_VERSION)
        self.assertEqual(self._data_bytes(),
                         {"assistant.db": b"DB-BYTES-1\n",
                          "notes.txt": b"keep me\n"})

    def test_apply_refuses_protected_path_in_marker(self):
        self._patch_test_key(self.new_pub)
        marker = self._stage_new()
        staged = (self.data_dir / "update_staging" / NEW_VERSION
                  / "VYUK.app")
        (staged / ".env").write_text("STOLEN=1\n")
        marker["files"][".env"] = _sha("STOLEN=1\n")
        (self.data_dir / "update_staging" / "staged.json").write_text(
            json.dumps(marker, indent=2), encoding="utf-8")
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "rolled_back")
        self.assertIn("protected", result["reason"])
        self.assertFalse((self.apps / "VYUK.app" / ".env").exists())

    def test_apply_refuses_bad_manifest_signature(self):
        # Stage a bundle whose manifest signature cannot verify.
        bad_src = self.root / "badsig-src" / "VYUK.app"
        _write_bundle(bad_src, NEW_VERSION, sign=False)
        self._stage_new(bundle_src=bad_src)
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "rolled_back")
        self.assertIn("manifest", result["reason"])
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            OLD_VERSION)

    def test_apply_refuses_plist_version_mismatch(self):
        # The staged bundle LIES: marker says 6.4.0, the plist
        # says 6.3.0. Version-last: it must never land.
        lying_src = self.root / "lie-src" / "VYUK.app"
        _write_bundle(lying_src, NEW_VERSION, plist_version=OLD_VERSION)
        self._stage_new(bundle_src=lying_src)
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "rolled_back")
        self.assertIn("reports version", result["reason"])
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            OLD_VERSION)

    def test_apply_nothing_staged(self):
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "none")

    def test_apply_discards_stale_staging(self):
        stale_src = self.root / "stale-src" / "VYUK.app"
        _write_bundle(stale_src, "6.2.0")
        self._stage_new(bundle_src=stale_src, version="6.2.0")
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "none")
        self.assertEqual(result["detail"], "stale staging discarded")
        self.assertFalse((self.data_dir / "update_staging").exists())

    def test_apply_not_applicable_without_bundle(self):
        result = updater_mac.apply_staged_mac(
            bundle=self.root / "missing.app", data_dir=self.data_dir)
        self.assertEqual(result["state"], "not_applicable")

    def test_apply_needs_manual_when_install_dir_not_writable(self):
        self._patch_test_key(self.new_pub)
        self._stage_new()
        with mock.patch.object(updater_mac, "_writable_probe",
                              return_value=False):
            result = updater_mac.apply_staged_mac(
                bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "needs_manual")
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            OLD_VERSION)

    def test_apply_never_raises(self):
        # A data dir that cannot even be created (a file in the
        # way) must still return a dict, not raise.
        blocker = self.root / "blocker"
        blocker.write_text("x")
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=blocker / "data")
        self.assertIsInstance(result, dict)
        self.assertIn("state", result)

    # -- recovery --------------------------------------------------------

    def _write_journal(self, record):
        updater_mac._write_mac_journal(record, self.data_dir)

    def _backup_old(self):
        backup = self.data_dir / "update_backup" / OLD_VERSION / "VYUK.app"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(self.old_bundle, backup)
        return backup

    def test_recovery_crash_before_swap_keeps_old(self):
        self._backup_old()
        self._stage_new()
        self._write_journal({
            "kind": "mac-app", "version": NEW_VERSION,
            "from_version": OLD_VERSION,
            "backup_dir": f"update_backup/{OLD_VERSION}",
            "bundle": "VYUK.app", "inventory": [],
            "phase": "swapping"})
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "rolled_back")
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            OLD_VERSION)
        self.assertFalse(
            (self.data_dir / "update_apply.json").exists())

    def test_recovery_crash_after_swap_keeps_new(self):
        # The swap completed but the journal never reached "done":
        # a bundle swap is atomic, so the new bundle in place is
        # a completed swap, not a mixed tree — it is kept.
        self._backup_old()
        shutil.rmtree(self.old_bundle)
        shutil.copytree(self.new_bundle_src, self.old_bundle)
        self._write_journal({
            "kind": "mac-app", "version": NEW_VERSION,
            "from_version": OLD_VERSION,
            "backup_dir": f"update_backup/{OLD_VERSION}",
            "bundle": "VYUK.app", "inventory": [],
            "phase": "swapping"})
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "applied")
        self.assertEqual(result["to"], NEW_VERSION)
        self.assertEqual(result["relaunch_bundle"],
                         str(self.apps / "VYUK.app"))
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            NEW_VERSION)

    def test_recovery_crash_between_renames_restores_backup(self):
        # The old bundle is in backup and the install location is
        # EMPTY — the lexical path (not the existence-checked
        # one) must find the location and restore the backup.
        backup = self._backup_old()
        shutil.rmtree(self.old_bundle)
        self._write_journal({
            "kind": "mac-app", "version": NEW_VERSION,
            "from_version": OLD_VERSION,
            "backup_dir": f"update_backup/{OLD_VERSION}",
            "bundle": "VYUK.app", "inventory": [],
            "phase": "swapping"})
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "rolled_back")
        self.assertTrue(self.old_bundle.is_dir())
        self.assertEqual(
            updater_mac._bundle_version(self.old_bundle), OLD_VERSION)
        self.assertFalse(backup.exists())

    def test_recovery_phase_done_cleans_up(self):
        self._write_journal({
            "kind": "mac-app", "version": NEW_VERSION,
            "from_version": OLD_VERSION,
            "backup_dir": f"update_backup/{OLD_VERSION}",
            "bundle": "VYUK.app", "inventory": [],
            "phase": "done"})
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "applied")
        self.assertEqual(result["to"], NEW_VERSION)
        self.assertFalse(
            (self.data_dir / "update_apply.json").exists())

    def test_recovery_missing_backup_is_error_and_touches_nothing(self):
        self._write_journal({
            "kind": "mac-app", "version": NEW_VERSION,
            "from_version": OLD_VERSION,
            "backup_dir": "update_backup/6.3.0",
            "bundle": "VYUK.app", "inventory": [],
            "phase": "swapping"})
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "error")
        self.assertIn("backup is missing", result["message"])
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            OLD_VERSION)
        # The journal is left in place for a human to see.
        self.assertTrue(
            (self.data_dir / "update_apply.json").exists())

    def test_recovery_unreadable_journal_is_error(self):
        (self.data_dir / "update_apply.json").write_text(
            "{not json", encoding="utf-8")
        result = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(result["state"], "error")
        self.assertIn("unreadable", result["message"])
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            OLD_VERSION)

    # -- rollback / discard ----------------------------------------------

    def test_rollback_round_trip(self):
        self._patch_test_key(self.new_pub)
        self._stage_new()
        applied = updater_mac.apply_staged_mac(
            bundle=self.old_bundle, data_dir=self.data_dir)
        self.assertEqual(applied["state"], "applied")
        # The running version is now 6.4.0 for the rollback scan:
        # rollback_available compares against core VERSION
        # (6.3.0), so emulate the new run by pointing the scan at
        # a backup whose version is older than the *installed*
        # bundle. The scan itself reads the live VERSION, so
        # instead assert via the journal flow below.
        req = updater_mac.rollback_to_previous_mac(
            bundle=self.apps / "VYUK.app", data_dir=self.data_dir)
        # NOTE: rollback_available compares backup versions
        # against the RUNNING version (6.3.0 in this test
        # process), so a 6.3.0 backup is not "older" — the
        # request is refused here, and the perform path is
        # exercised directly below instead.
        self.assertEqual(req["state"], "none")
        # Perform the rollback the way apply_staged_mac would at
        # next startup: write the journal by hand with the
        # backup the apply left behind.
        self._write_journal({
            "kind": "mac-app", "phase": "rollback_requested",
            "version": OLD_VERSION, "from_version": NEW_VERSION,
            "backup_dir": f"update_backup/{OLD_VERSION}",
            "bundle": "VYUK.app", "inventory": []})
        result = updater_mac.apply_staged_mac(
            bundle=self.apps / "VYUK.app", data_dir=self.data_dir)
        self.assertEqual(result["state"], "rolled_back")
        self.assertEqual(result["version"], OLD_VERSION)
        self.assertEqual(result["relaunch_bundle"],
                         str(self.apps / "VYUK.app"))
        self.assertEqual(
            updater_mac._bundle_version(self.apps / "VYUK.app"),
            OLD_VERSION)
        self.assertFalse(
            (self.data_dir / "update_backup" / OLD_VERSION).exists())
        self.assertFalse(
            (self.data_dir / "update_applied.json").exists())

    def test_rollback_available_scans_backups(self):
        self.assertFalse(updater_mac.rollback_available_mac(
            data_dir=self.data_dir)["available"])
        self._backup_old()
        avail = updater_mac.rollback_available_mac(
            data_dir=self.data_dir)
        # The backup (6.3.0) is NOT older than the running
        # version (6.3.0) in this test process, so it is not a
        # rollback target — the scan is version-honest, and a
        # garbled backup is skipped rather than trusted.
        self.assertFalse(avail["available"])
        garbled = (self.data_dir / "update_backup" / "9.9.9"
                   / "VYUK.app")
        _write_bundle(garbled, "9.9.9")
        # 9.9.9 is NEWER than running — still not a target.
        self.assertFalse(updater_mac.rollback_available_mac(
            data_dir=self.data_dir)["available"])
        older = (self.data_dir / "update_backup" / "6.2.0"
                 / "VYUK.app")
        _write_bundle(older, "6.2.0")
        avail = updater_mac.rollback_available_mac(
            data_dir=self.data_dir)
        self.assertTrue(avail["available"])
        self.assertEqual(avail["version"], "6.2.0")

    def test_discard_staged_update(self):
        self._stage_new()
        self.assertIsNotNone(updater_mac.pending_update_mac(
            data_dir=self.data_dir))
        result = updater_mac.discard_staged_update_mac(
            data_dir=self.data_dir)
        self.assertEqual(result["state"], "discarded")
        self.assertEqual(result["version"], NEW_VERSION)
        self.assertIsNone(updater_mac.pending_update_mac(
            data_dir=self.data_dir))
        self.assertEqual(
            updater_mac.discard_staged_update_mac(
                data_dir=self.data_dir)["state"], "none")

    def test_relaunch_bundle_uses_open(self):
        runner = _FakeRunner()
        self.assertTrue(updater_mac.relaunch_bundle(
            self.apps / "VYUK.app", runner=runner))
        self.assertEqual(runner.calls,
                         [["open", str(self.apps / "VYUK.app")]])
        failing = _FakeRunner(fail=True)
        self.assertFalse(updater_mac.relaunch_bundle(
            self.apps / "VYUK.app", runner=failing))

    # -- updater.py dispatch ----------------------------------------------

    def test_dispatch_mac_apply(self):
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(
                    updater_mac, "apply_staged_mac",
                    return_value={"state": "applied",
                                  "relaunch_bundle": "/x"}) as stub:
            result = updater.apply_staged()
        stub.assert_called_once_with()
        self.assertEqual(result["state"], "applied")

    def test_dispatch_mac_pending_returns_none_not_tree(self):
        # The sentinel case: the Mac pending call legitimately
        # returns None, and must NOT fall through to the tree
        # updater (which would report a staged tree update).
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(
                    updater_mac, "pending_update_mac",
                    return_value=None), \
                mock.patch.object(
                    updater, "_pending_update_tree",
                    return_value={"state": "staged",
                                  "version": "9.9.9"}):
            self.assertIsNone(updater.pending_update())

    def test_dispatch_linux_keeps_tree_updater(self):
        # Nothing staged in the real tree: the tree updater
        # answers "none" and no Mac code runs.
        with mock.patch.object(
                updater_mac, "apply_staged_mac",
                side_effect=AssertionError("Mac code ran on Linux")):
            result = updater.apply_staged()
        self.assertEqual(result["state"], "none")

    def test_dispatch_source_mac_keeps_tree_updater(self):
        # darwin but NOT frozen (a source run): the tree updater
        # applies — the package root IS the tree there.
        with mock.patch.object(sys, "platform", "darwin"), \
                mock.patch.object(
                    updater_mac, "apply_staged_mac",
                    side_effect=AssertionError("Mac code ran unfrozen")):
            result = updater.apply_staged()
        self.assertEqual(result["state"], "none")


class UninstallerCase(unittest.TestCase):
    """PF-24 on Mac: default keep, explicit delete only."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="macuninst_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = Path(self.tmp) / "home"
        self.home.mkdir()
        self.app = self.home / "Applications" / "VYUK.app"
        _write_bundle(self.app, OLD_VERSION)
        self.data_dir = self.home.joinpath(
            "Library", "Application Support", "VYUK")
        self.data_dir.mkdir(parents=True)
        (self.data_dir / "assistant.db").write_bytes(b"DB\n")
        (self.data_dir / "settings.json").write_text("{}\n")

    def test_plan_default_keep(self):
        plan = uninstaller_mac.plan_uninstall(
            bundle=self.app, home=self.home)
        self.assertTrue(plan["ok"])
        self.assertFalse(plan["delete_data"])
        self.assertIsNone(plan["delete_target"])
        self.assertEqual(plan["trash_target"], str(self.app))
        self.assertTrue(any(s.startswith("Keep") for s in plan["steps"]))
        self.assertFalse(any(s.startswith("Delete")
                             for s in plan["steps"]))

    def test_plan_explicit_delete(self):
        plan = uninstaller_mac.plan_uninstall(
            bundle=self.app, home=self.home, delete_data=True)
        self.assertTrue(plan["ok"])
        self.assertTrue(plan["delete_data"])
        self.assertEqual(plan["delete_target"], str(self.data_dir))
        self.assertTrue(any("Delete" in s for s in plan["steps"]))

    def test_plan_refuses_non_app_bundle(self):
        plan = uninstaller_mac.plan_uninstall(
            bundle=self.home / "Applications", home=self.home)
        self.assertFalse(plan["ok"])
        self.assertIn("no VYUK.app", plan["error"])

    def test_plan_refuses_missing_bundle(self):
        plan = uninstaller_mac.plan_uninstall(
            bundle=self.home / "Applications" / "Gone.app",
            home=self.home)
        self.assertFalse(plan["ok"])

    def test_plan_refuses_symlink_escape_on_delete(self):
        # "Application Support" is a symlink escaping elsewhere:
        # the resolved data dir is outside home, so the delete
        # choice is refused even when explicitly asked for.
        evil = Path(self.tmp) / "evil"
        evil.mkdir()
        support = self.home / "Library" / "Application Support"
        shutil.rmtree(support)
        support.symlink_to(evil, target_is_directory=True)
        plan = uninstaller_mac.plan_uninstall(
            bundle=self.app, home=self.home, delete_data=True)
        self.assertFalse(plan["ok"])
        self.assertIn("refusing to delete data", plan["error"])
        # ...but the keep plan still works (nothing is deleted).
        keep = uninstaller_mac.plan_uninstall(
            bundle=self.app, home=self.home, delete_data=False)
        self.assertTrue(keep["ok"])

    def test_request_uninstall_keep_never_deletes_data(self):
        runner = _FakeRunner()
        result = uninstaller_mac.request_uninstall(
            delete_data=False, bundle=self.app, home=self.home,
            runner=runner)
        self.assertEqual(result["state"], "uninstall_requested")
        self.assertFalse(result["delete_data"])
        self.assertIn("kept", result["detail"])
        (self.assertEqual(len(runner.calls), 1))
        shell = runner.calls[0][2]
        self.assertIn("osascript", shell)
        self.assertIn("to trash", shell)
        self.assertIn(str(self.app), shell)
        # No rm -rf of the bundle, and no rm -rf of the data dir.
        self.assertNotIn("rm -rf", shell)
        self.assertTrue((self.data_dir / "assistant.db").exists())

    def test_request_uninstall_delete_removes_only_data_dir(self):
        runner = _FakeRunner()
        result = uninstaller_mac.request_uninstall(
            delete_data=True, bundle=self.app, home=self.home,
            runner=runner)
        self.assertEqual(result["state"], "uninstall_requested")
        self.assertTrue(result["delete_data"])
        shell = runner.calls[0][2]
        self.assertIn("rm -rf -- " + shlex.quote(str(self.data_dir)),
                      shell)
        # The bundle itself is still only ever trashed, never rm'd.
        self.assertNotIn(f"rm -rf -- {str(self.app)}", shell)
        # Registration leftovers are removed by exact path.
        self.assertIn("com.vyuk.plist", shell)
        self.assertIn("com.vyuk.browser_host.json", shell)

    def test_request_uninstall_runner_failure_is_error(self):
        runner = _FakeRunner(fail=True)
        result = uninstaller_mac.request_uninstall(
            delete_data=False, bundle=self.app, home=self.home,
            runner=runner)
        self.assertEqual(result["state"], "error")

    def test_request_uninstall_never_raises(self):
        result = uninstaller_mac.request_uninstall(
            delete_data=False, bundle=None, home=self.home,
            runner=_FakeRunner())
        self.assertEqual(result["state"], "error")

    def test_shell_script_guards(self):
        script = (Path(__file__).resolve().parent.parent
                  / "installer" / "uninstall-vyuk-mac.sh")
        self.assertTrue(script.is_file())
        text = script.read_text(encoding="utf-8")
        # Default is keep: the only rm -rf of the data dir sits
        # inside the --delete-data branch.
        self.assertIn("--delete-data", text)
        self.assertIn('rm -rf -- "$DATA_DIR"', text)
        self.assertNotIn("rm -rf -- \"$APP\"", text)
        # Argument guards run on Linux (osascript is absent, so
        # the Trash step cannot run here — but the guards run
        # before it).
        env = dict(os.environ, HOME=str(self.home))
        done = subprocess.run(
            ["sh", str(script), "--help"], capture_output=True,
            text=True, env=env)
        self.assertEqual(done.returncode, 0)
        done = subprocess.run(
            ["sh", str(script), "--bogus"], capture_output=True,
            text=True, env=env)
        self.assertEqual(done.returncode, 2)
        done = subprocess.run(
            ["sh", str(script), "--app", str(self.home)],
            capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 1)
        self.assertIn("not a .app bundle", done.stdout + done.stderr)
        done = subprocess.run(
            ["sh", str(script), "--app",
             str(self.home / "Applications" / "Gone.app")],
            capture_output=True, text=True, env=env)
        self.assertEqual(done.returncode, 1)
        # Data untouched by every guarded run above.
        self.assertTrue((self.data_dir / "assistant.db").exists())


class FrozenAutostartCase(unittest.TestCase):
    """Phase 6 owed item: prove darwin_autostart_argv() against
    the real .app layout — sys.executable inside
    <app>/Contents/MacOS/ in a PyInstaller BUNDLE."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="macargv_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.app = Path(self.tmp) / "VYUK.app"
        self.binary = self.app / "Contents" / "MacOS" / "vyuk"
        self.binary.parent.mkdir(parents=True)
        self.binary.write_bytes(b"fake\n")

    def _frozen(self):
        return (mock.patch.object(sys, "frozen", True, create=True),
                mock.patch.object(sys, "executable", str(self.binary)),
                mock.patch.object(sys, "platform", "darwin"))

    def test_frozen_argv_is_bundle_binary_plus_minimized(self):
        patches = self._frozen()
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        argv = presence.darwin_autostart_argv()
        self.assertEqual(argv, [str(self.binary), "--minimized"])

    def test_plist_for_frozen_argv_is_valid_and_exact(self):
        argv = [str(self.binary), "--minimized"]
        text = presence._darwin_plist_text(argv)
        # Valid XML the way launchctl would read it.
        parsed = plistlib.loads(text.encode("utf-8"))
        self.assertEqual(parsed["Label"], "com.vyuk")
        self.assertEqual(parsed["ProgramArguments"], argv)
        self.assertIs(parsed["RunAtLoad"], True)
        self.assertNotIn("KeepAlive", parsed)

    def test_set_autostart_writes_frozen_plist(self):
        patches = self._frozen()
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        home = Path(self.tmp) / "home"
        runner = _FakeRunner()
        message = presence.set_autostart(
            True, home=home, launchctl_runner=runner)
        plist_path = (home / "Library" / "LaunchAgents"
                      / "com.vyuk.plist")
        self.assertTrue(plist_path.is_file())
        parsed = plistlib.loads(plist_path.read_bytes())
        self.assertEqual(parsed["ProgramArguments"],
                         [str(self.binary), "--minimized"])
        self.assertIs(parsed["RunAtLoad"], True)
        self.assertNotIn("KeepAlive", parsed)
        self.assertIn("Auto-start is on", message)
        self.assertTrue(presence.autostart_enabled(home=home))

    def test_source_argv_still_points_at_main_py(self):
        # No frozen flag: the source layout is unchanged.
        with mock.patch.object(sys, "platform", "darwin"):
            argv = presence.darwin_autostart_argv()
        self.assertEqual(argv[0], sys.executable)
        self.assertTrue(argv[1].endswith("main.py"))
        self.assertEqual(argv[-1], "--minimized")


if __name__ == "__main__":
    unittest.main()
