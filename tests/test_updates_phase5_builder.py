"""Updates Phase 5 (part 1) — update-zip builder + pre-publish
verifier + manifest rollout fields (U-02 / U-04 / U-15).

Covers, without Qt and without Windows:
- the builder refuses (U-15) when the tree's core/version.py
  disagrees with the requested version, and when the tree has
  no version proof at all;
- the builder excludes data/ and every credential path by
  construction (planted .env, .env.local, google_token.json,
  .vyuk_secret_key, a nested gui/.env, data/ files, .git/ and
  __pycache__ never appear in the zip) while the shipped
  template .env.example DOES ship;
- the builder is deterministic (same tree twice -> same bytes,
  same SHA-256) and emits the manifest fields (url + sha256);
- the verifier catches a hand-crafted bad zip for EACH of
  zip-slip, credential path, data/ payload, and version
  mismatch, names the failing rule, exits non-zero, and still
  writes a verification record;
- the verifier refuses a zip whose install manifest is
  missing, unsigned, wrong-key signed, tampered, or does not
  cover the zip's *.py files (manifest_signed) — the loopback
  end-to-end proof caught a manifest-less zip passing every
  shape check and then dying at apply, so the verifier closes
  that gap before signing;
- the verifier's inventory is exactly the inventory the
  staging marker would carry: a loopback _extract_staged run
  (fake app root behind the NOVA_APP_ROOT seam) against a
  builder-built zip produces the identical {relpath: sha256};
- the verifier accepts a zip wrapped in one top folder named
  after the package root, with the extractor's prefix rule;
- build_update_manifest() accepts valid rollout fields and
  raises ValueError on malformed ones, never silently
  defaulting; update_manifest_bytes() stays the only
  canonicaliser.

No test here touches the release signing key, publishes
anything, or needs a real frozen tree — none exists in this
cell, so the frozen-tree build is UNVERIFIED here and stays
owed on the release machine (see the phase note). The loopback
proof uses a source-shaped fixture tree, which is the shape
the extractor stages.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import install_polish as ip  # noqa: E402
from core import skill_signing  # noqa: E402
from core.health import integrity as integrity_mod  # noqa: E402
from core.health import updater_stage  # noqa: E402

NEW_VERSION = "6.4.0"
NEW_VERSION_TEXT = 'VERSION = "6.4.0"\n'
WRONG_VERSION_TEXT = 'VERSION = "9.9.9"\n'


def _load_script(name: str):
    """Loads a scripts/*.py file as a module (scripts/ is not a
    package)."""
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(
        path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


builder = _load_script("build_update_zip.py")
verifier = _load_script("verify_update_zip.py")


def _sign_install_manifest(tree: Path, seed: bytes) -> bytes:
    """Build the tree's signed install manifest (the ship-gate's
    job in production) and write install_manifest.json + .sig
    into the tree. Returns the public key (hex). A tree without
    one is not a shippable tree: apply_staged() refuses it."""
    manifest = integrity_mod.build_manifest(tree)
    raw = integrity_mod.manifest_bytes(manifest)
    (tree / "install_manifest.json").write_bytes(raw)
    sig = skill_signing.sign_message(seed, raw)
    (tree / "install_manifest.json.sig").write_text(
        base64.b64encode(sig).decode("ascii") + "\n",
        encoding="utf-8")
    return skill_signing.public_key_from_seed(seed)


def _fixture_tree(base: Path, version_text: str = NEW_VERSION_TEXT,
                  seed: bytes | None = None) -> Path:
    """A small source-shaped app tree, with planted files the
    builder must never ship. Returns the tree root. When `seed`
    is given, the tree also carries its signed install manifest
    (a frozen tree always does; a tree without one cannot pass
    --verify's manifest_signed check)."""
    tree = base / "app"
    (tree / "core").mkdir(parents=True)
    (tree / "gui").mkdir(parents=True)
    (tree / "data" / "sub").mkdir(parents=True)
    (tree / ".git").mkdir(parents=True)
    (tree / "core" / "__pycache__").mkdir(parents=True)
    (tree / "core" / "version.py").write_text(
        version_text, encoding="utf-8")
    (tree / "core" / "__init__.py").write_text("", encoding="utf-8")
    (tree / "core" / "something.py").write_text(
        "VALUE = 1\n", encoding="utf-8")
    (tree / "gui" / "window.py").write_text(
        "# window\n", encoding="utf-8")
    (tree / "main.py").write_text("# main\n", encoding="utf-8")
    (tree / ".env.example").write_text(
        "PLACEHOLDER=1\n", encoding="utf-8")
    # Planted: none of these may appear in the zip.
    (tree / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tree / ".env.local").write_text("SECRET=1\n", encoding="utf-8")
    (tree / "google_token.json").write_text("{}\n", encoding="utf-8")
    (tree / ".vyuk_secret_key").write_text("x\n", encoding="utf-8")
    (tree / "gui" / ".env").write_text("SECRET=1\n", encoding="utf-8")
    (tree / "data" / "notes.txt").write_text("user\n", encoding="utf-8")
    (tree / "data" / "sub" / "x.bin").write_bytes(b"\x00\x01")
    (tree / ".git" / "config").write_text("[core]\n", encoding="utf-8")
    (tree / "core" / "__pycache__" / "x.pyc").write_bytes(b"\x00")
    if seed is not None:
        _sign_install_manifest(tree, seed)
    return tree


def _handcrafted_zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return path


def _good_entries(version_text: str = NEW_VERSION_TEXT
                  ) -> dict[str, bytes]:
    return {
        "core/version.py": version_text.encode("utf-8"),
        "core/something.py": b"VALUE = 1\n",
        "main.py": b"# main\n",
    }


def _signed_entries(entries: dict[str, bytes], seed: bytes
                    ) -> dict[str, bytes]:
    """Adds a signed install manifest covering the *.py entries
    (the ship-gate's job in production). Keys are effective
    rels; wrap AFTER calling this for the wrapped shape."""
    files = {name: hashlib.sha256(data).hexdigest()
             for name, data in sorted(entries.items())
             if name.endswith(".py")}
    manifest = {"format": 1, "files": files}
    raw = integrity_mod.manifest_bytes(manifest)
    sig = skill_signing.sign_message(seed, raw)
    return {**entries,
            "install_manifest.json": raw,
            "install_manifest.json.sig":
                base64.b64encode(sig).decode("ascii") + "\n"}


class BuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        # The fixture tree carries a signed install manifest
        # (test keypair) so --verify's manifest_signed check has
        # something real to check; the key is passed explicitly
        # because the verifier subprocess cannot see a patch.
        self.seed = os.urandom(32)
        self.pub = skill_signing.public_key_from_seed(self.seed)
        self.tree = _fixture_tree(self.base, seed=self.seed)
        self.out = self.base / "vyuk-update-6.4.0.zip"

    def test_builds_bare_tree_zip_with_manifest_fields(self):
        summary = builder.build_update_zip(
            self.tree, NEW_VERSION, self.out)
        self.assertEqual(summary["version"], NEW_VERSION)
        self.assertEqual(summary["manifest"]["version"], NEW_VERSION)
        self.assertEqual(summary["manifest"]["sha256"],
                         summary["sha256"])
        self.assertIn(NEW_VERSION, summary["manifest"]["url"])
        self.assertEqual(summary["size_bytes"],
                         self.out.stat().st_size)
        self.assertEqual(summary["sha256"],
                         hashlib.sha256(
                             self.out.read_bytes()).hexdigest())
        with zipfile.ZipFile(self.out) as archive:
            names = archive.namelist()
        # Bare tree: core/version.py at the zip root, no wrapper.
        self.assertIn("core/version.py", names)
        self.assertIn("main.py", names)
        self.assertNotIn("app/core/version.py", names)

    def test_builder_excludes_data_and_credentials(self):
        builder.build_update_zip(self.tree, NEW_VERSION, self.out)
        with zipfile.ZipFile(self.out) as archive:
            names = set(archive.namelist())
        for banned in (".env", ".env.local", "google_token.json",
                       ".vyuk_secret_key", "gui/.env",
                       "data/notes.txt", "data/sub/x.bin",
                       ".git/config",
                       "core/__pycache__/x.pyc"):
            self.assertNotIn(banned, names, banned)
        # The shipped template is payload, not a credential.
        self.assertIn(".env.example", names)
        self.assertIn("core/something.py", names)

    def test_builder_is_deterministic(self):
        first = builder.build_update_zip(
            self.tree, NEW_VERSION, self.out)
        second_path = self.base / "second.zip"
        second = builder.build_update_zip(
            self.tree, NEW_VERSION, second_path)
        self.assertEqual(first["sha256"], second["sha256"])
        self.assertEqual(self.out.read_bytes(),
                         second_path.read_bytes())

    def test_builder_refuses_version_mismatch(self):
        with self.assertRaises(ValueError) as ctx:
            builder.build_update_zip(self.tree, "6.4.1", self.out)
        self.assertIn("6.4.0", str(ctx.exception))
        self.assertIn("6.4.1", str(ctx.exception))
        self.assertFalse(self.out.exists())

    def test_builder_refuses_tree_without_version_proof(self):
        (self.tree / "core" / "version.py").unlink()
        with self.assertRaises(ValueError):
            builder.build_update_zip(self.tree, NEW_VERSION, self.out)

    def test_builder_cli_refuses_mismatch_and_exits_nonzero(self):
        code = builder.main(["--tree", str(self.tree),
                             "--version", "6.4.1",
                             "--out", str(self.out)])
        self.assertNotEqual(code, 0)
        self.assertFalse(self.out.exists())

    def test_builder_cli_verify_flag_emits_fields_on_success(self):
        stream = io.StringIO()
        with mock.patch.object(sys, "stdout", stream):
            code = builder.main(["--tree", str(self.tree),
                                 "--out", str(self.out), "--verify",
                                 "--public-key", self.pub.hex()])
        self.assertEqual(code, 0)
        summary = json.loads(stream.getvalue())
        self.assertEqual(summary["manifest"]["sha256"],
                         summary["sha256"])
        self.assertTrue((self.base / "vyuk-update-6.4.0.verify.json")
                        .is_file())

    def test_builder_cli_verify_flag_refuses_fields_on_failure(self):
        # The wiring, not the verifier: if verification fails,
        # no manifest fields may be printed.
        stream = io.StringIO()
        with mock.patch.object(sys, "stdout", stream), \
                mock.patch.object(builder, "_run_verifier",
                                  return_value=1):
            code = builder.main(["--tree", str(self.tree),
                                 "--out", str(self.out), "--verify"])
        self.assertNotEqual(code, 0)
        self.assertEqual(stream.getvalue(), "")

    def test_builder_cli_uses_tree_version_when_omitted(self):
        stream = io.StringIO()
        with mock.patch.object(sys, "stdout", stream):
            code = builder.main(["--tree", str(self.tree),
                                 "--out", str(self.out)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stream.getvalue())["version"],
                         NEW_VERSION)

    def test_builder_cli_subprocess_smoke(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts"
                                 / "build_update_zip.py"),
             "--tree", str(self.tree), "--out", str(self.out),
             "--url",
             "https://github.com/Ththeaayur/VYUK/releases/download"
             "/v6.4.0/vyuk-update-6.4.0.zip", "--verify",
             "--public-key", self.pub.hex()],
            capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(
            summary["manifest"]["url"],
            "https://github.com/Ththeaayur/VYUK/releases/download"
            "/v6.4.0/vyuk-update-6.4.0.zip")


class VerifierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.seed = os.urandom(32)
        self.pub = skill_signing.public_key_from_seed(self.seed)
        self.tree = _fixture_tree(self.base, seed=self.seed)
        self.zip_path = self.base / "vyuk-update-6.4.0.zip"
        builder.build_update_zip(self.tree, NEW_VERSION, self.zip_path)

    def _record_for(self, zip_path: Path, version: str = NEW_VERSION,
                    root_name: str = "app",
                    public_key: bytes | None = None) -> dict:
        return verifier.verify_update_zip(
            zip_path, version, root_name,
            public_key=public_key if public_key is not None
            else self.pub)

    def _failed(self, record: dict) -> list[str]:
        return [c["name"] for c in record["checks"] if not c["ok"]]

    def test_good_zip_verifies_and_record_is_complete(self):
        record = self._record_for(self.zip_path)
        self.assertTrue(record["ok"], record)
        self.assertEqual(record["version"], NEW_VERSION)
        self.assertEqual(record["files"], 8)  # version + 2 core
        # files + gui + main + .env.example + install manifest
        # + its signature
        self.assertEqual(record["sha256"], hashlib.sha256(
            self.zip_path.read_bytes()).hexdigest())
        self.assertIsNotNone(record["inventory_sha256"])
        self.assertIsNotNone(record["verified_at"])
        self.assertTrue(all(c["ok"] for c in record["checks"]))
        names = {c["name"] for c in record["checks"]}
        self.assertEqual(names, {"zip_readable", "no_zip_slip",
                                 "no_protected", "no_data_paths",
                                 "version_present", "version_match",
                                 "manifest_signed", "inventory"})

    def test_verifier_inventory_matches_staging_marker(self):
        # Loopback proof: the extractor stages this zip into a
        # fake app root, and its marker inventory must be exactly
        # the verifier's inventory.
        record = self._record_for(self.zip_path)
        fake_root = self.base / "fake-app"
        fake_root.mkdir()
        old = os.environ.get("NOVA_APP_ROOT")
        os.environ["NOVA_APP_ROOT"] = str(fake_root)
        self.addCleanup(lambda: os.environ.__setitem__(
            "NOVA_APP_ROOT", old) if old is not None else
            os.environ.pop("NOVA_APP_ROOT", None))
        extracted = updater_stage._extract_staged(
            self.zip_path, NEW_VERSION)
        self.assertNotIn("error", extracted, extracted)
        staged = fake_root / "data" / "update_staging" / NEW_VERSION
        self.assertEqual(
            (staged / "core" / "version.py").read_text(
                encoding="utf-8"), NEW_VERSION_TEXT)
        inventory = extracted["files"]
        canonical = json.dumps(inventory, sort_keys=True,
                               separators=(",", ":"),
                               ensure_ascii=True).encode("utf-8")
        self.assertEqual(
            hashlib.sha256(canonical).hexdigest(),
            record["inventory_sha256"])
        self.assertEqual(len(inventory), record["files"])

    def test_verifier_catches_zip_slip(self):
        for bad in ("../evil.py", "core/../../evil.py",
                    "/tmp/evil.py"):
            path = self.base / "slip.zip"
            _handcrafted_zip(path, {
                **_good_entries(), bad: b"evil\n"})
            record = self._record_for(path)
            self.assertFalse(record["ok"], bad)
            self.assertIn("no_zip_slip", self._failed(record), bad)

    def test_verifier_catches_credential_path(self):
        for bad in (".env", "core/.env", "google_token.json",
                    "gui/.env.local"):
            path = self.base / "cred.zip"
            _handcrafted_zip(path, {
                **_good_entries(), bad: b"SECRET=1\n"})
            record = self._record_for(path)
            self.assertFalse(record["ok"], bad)
            self.assertIn("no_protected", self._failed(record), bad)

    def test_verifier_catches_data_payload(self):
        path = self.base / "data.zip"
        _handcrafted_zip(path, {
            **_good_entries(), "data/notes.txt": b"user\n"})
        record = self._record_for(path)
        self.assertFalse(record["ok"])
        self.assertIn("no_data_paths", self._failed(record))

    def test_verifier_catches_version_mismatch(self):
        path = self.base / "wrong-version.zip"
        _handcrafted_zip(path, _good_entries(WRONG_VERSION_TEXT))
        record = self._record_for(path)
        self.assertFalse(record["ok"])
        self.assertIn("version_match", self._failed(record))
        self.assertEqual(record["version"], "9.9.9")

    def test_verifier_catches_missing_version_file(self):
        path = self.base / "no-version.zip"
        entries = _good_entries()
        del entries["core/version.py"]
        _handcrafted_zip(path, entries)
        record = self._record_for(path)
        self.assertFalse(record["ok"])
        self.assertIn("version_present", self._failed(record))
        self.assertIn("version_match", self._failed(record))

    def test_verifier_rejects_missing_install_manifest(self):
        # A zip with no install manifest at all: every shape
        # check passes, but apply_staged() would refuse it — so
        # must the verifier. (This is the gap the loopback
        # end-to-end proof caught.)
        path = self.base / "no-manifest.zip"
        _handcrafted_zip(path, _good_entries())
        record = self._record_for(path)
        self.assertFalse(record["ok"])
        self.assertIn("manifest_signed", self._failed(record))

    def test_verifier_rejects_unsigned_install_manifest(self):
        entries = _good_entries()
        files = {n: hashlib.sha256(d).hexdigest()
                 for n, d in sorted(entries.items())
                 if n.endswith(".py")}
        raw = integrity_mod.manifest_bytes(
            {"format": 1, "files": files})
        path = self.base / "unsigned.zip"
        _handcrafted_zip(path, {**entries,
                                "install_manifest.json": raw})
        record = self._record_for(path)
        self.assertFalse(record["ok"])
        self.assertIn("manifest_signed", self._failed(record))

    def test_verifier_rejects_wrong_key_manifest(self):
        other_seed = os.urandom(32)
        path = self.base / "wrong-key.zip"
        _handcrafted_zip(
            path, _signed_entries(_good_entries(), other_seed))
        record = self._record_for(path)
        self.assertFalse(record["ok"])
        self.assertIn("manifest_signed", self._failed(record))

    def test_verifier_rejects_tampered_manifest(self):
        # Same manifest bytes plus one trailing space: the JSON
        # still parses and the coverage still matches, so only
        # the SIGNATURE can catch it — and it must.
        signed = _signed_entries(_good_entries(), self.seed)
        tampered = signed["install_manifest.json"] + b" "
        path = self.base / "tampered.zip"
        _handcrafted_zip(path, {**_good_entries(),
                                "install_manifest.json": tampered,
                                "install_manifest.json.sig":
                                    signed["install_manifest.json"
                                           ".sig"]})
        record = self._record_for(path)
        self.assertFalse(record["ok"])
        self.assertIn("manifest_signed", self._failed(record))

    def test_verifier_rejects_manifest_with_coverage_gap(self):
        # Manifest signed correctly but missing one .py file.
        entries = _good_entries()
        files = {n: hashlib.sha256(d).hexdigest()
                 for n, d in sorted(entries.items())
                 if n.endswith(".py") and n != "main.py"}
        raw = integrity_mod.manifest_bytes(
            {"format": 1, "files": files})
        sig = skill_signing.sign_message(self.seed, raw)
        path = self.base / "gap.zip"
        _handcrafted_zip(path, {
            **entries, "install_manifest.json": raw,
            "install_manifest.json.sig":
                base64.b64encode(sig).decode("ascii") + "\n"})
        record = self._record_for(path)
        self.assertFalse(record["ok"])
        self.assertIn("manifest_signed", self._failed(record))

    def test_verifier_accepts_signed_manifest(self):
        path = self.base / "signed.zip"
        _handcrafted_zip(
            path, _signed_entries(_good_entries(), self.seed))
        record = self._record_for(path)
        self.assertTrue(record["ok"], record)
        self.assertNotIn("manifest_signed", self._failed(record))

    def test_verifier_catches_unreadable_zip(self):
        path = self.base / "not-a-zip.zip"
        path.write_bytes(b"this is not a zip")
        record = self._record_for(path)
        self.assertFalse(record["ok"])
        self.assertIn("zip_readable", self._failed(record))

    def test_verifier_accepts_single_top_folder_wrap(self):
        # The extractor's wrapped shape: one top folder named
        # after the package root ("app" here, the fixture tree's
        # name). The manifest travels inside the wrap and lists
        # effective rels, exactly as the extractor stages them.
        path = self.base / "wrapped.zip"
        signed = _signed_entries(_good_entries(), self.seed)
        wrapped = {f"app/{name}": data
                   for name, data in signed.items()}
        _handcrafted_zip(path, wrapped)
        record = self._record_for(path, root_name="app")
        self.assertTrue(record["ok"], record)
        self.assertEqual(record["version"], NEW_VERSION)
        self.assertEqual(record["files"], 5)

    def test_verifier_rejects_top_folder_of_another_name(self):
        # Wrapped in a folder that is NOT the package root: the
        # extractor would stage a stray folder, so the version
        # proof is not where it must be.
        path = self.base / "other-wrap.zip"
        wrapped = {f"VYUK-6.4.0/{name}": data
                   for name, data in _good_entries().items()}
        _handcrafted_zip(path, wrapped)
        record = self._record_for(path, root_name="app")
        self.assertFalse(record["ok"])
        self.assertIn("version_present", self._failed(record))

    def test_verifier_cli_writes_record_and_exits(self):
        record_path = self.base / "custom-record.json"
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts"
                                 / "verify_update_zip.py"),
             "--zip", str(self.zip_path), "--version", NEW_VERSION,
             "--tree", str(self.tree),
             "--public-key", self.pub.hex(),
             "--record-out", str(record_path)],
            capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(result.returncode, 0, result.stderr)
        record = json.loads(record_path.read_text(encoding="utf-8"))
        self.assertTrue(record["ok"])
        self.assertEqual(record["files"], 8)

    def test_verifier_cli_failure_names_rule_and_exits_nonzero(self):
        path = self.base / "bad.zip"
        _handcrafted_zip(path, _good_entries(WRONG_VERSION_TEXT))
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts"
                                 / "verify_update_zip.py"),
             "--zip", str(path), "--version", NEW_VERSION],
            capture_output=True, text=True, cwd=str(ROOT))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("version_match", result.stderr)
        record = json.loads(
            path.with_suffix(".verify.json").read_text(
                encoding="utf-8"))
        self.assertFalse(record["ok"])

    def test_verifier_cli_manifest_version(self):
        manifest_path = self.base / "manifest.json"
        manifest_path.write_text(json.dumps(
            {"version": NEW_VERSION}), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts"
                                 / "verify_update_zip.py"),
             "--zip", str(self.zip_path),
             "--public-key", self.pub.hex(),
             "--manifest", str(manifest_path)],
            capture_output=True, text=True, cwd=str(ROOT))
        self.assertEqual(result.returncode, 0, result.stderr)


class ManifestRolloutTests(unittest.TestCase):
    def test_valid_rollout_fields_accepted(self):
        manifest = ip.build_update_manifest(
            "6.4.0", url="https://example.invalid/v.zip",
            sha256="0" * 64, notes="n", rollout_pct=25,
            cohorts=["early", "general"], revoked=False,
            revoked_versions=["6.3.0"])
        self.assertEqual(manifest["rollout_pct"], 25)
        self.assertEqual(manifest["cohorts"], ["early", "general"])
        self.assertIs(manifest["revoked"], False)
        self.assertEqual(manifest["revoked_versions"], ["6.3.0"])
        # update_manifest_bytes() stays the only canonicaliser.
        raw = ip.update_manifest_bytes(manifest)
        self.assertEqual(json.loads(raw.decode("utf-8")), manifest)
        self.assertEqual(raw, json.dumps(
            manifest, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True).encode("utf-8"))

    def test_rollout_fields_omitted_when_not_passed(self):
        manifest = ip.build_update_manifest("6.3.1")
        for key in ("rollout_pct", "cohorts", "revoked",
                    "revoked_versions"):
            self.assertNotIn(key, manifest)

    def test_malformed_rollout_pct_raises(self):
        for bad in (101, -1, "50", 50.0, True, None.__class__):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ip.build_update_manifest("6.4.0", rollout_pct=bad)

    def test_malformed_cohorts_raises(self):
        for bad in ("early", {"early"}, ["bogus"], [123],
                    ["early", "bogus"], [None]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ip.build_update_manifest("6.4.0", cohorts=bad)

    def test_malformed_revoked_raises(self):
        for bad in ("yes", 1, 0, "false"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ip.build_update_manifest("6.4.0", revoked=bad)

    def test_malformed_revoked_versions_raises(self):
        for bad in ("6.3.0", ["6.3.0", 123], [""], [None]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ip.build_update_manifest("6.4.0",
                                         revoked_versions=bad)

    def test_rollout_pct_boundaries_accepted(self):
        for pct in (0, 100):
            manifest = ip.build_update_manifest("6.4.0",
                                                rollout_pct=pct)
            self.assertEqual(manifest["rollout_pct"], pct)


if __name__ == "__main__":
    unittest.main()
