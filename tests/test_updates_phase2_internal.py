"""Updates Phase 2 — the internal-cohort mechanism (U-17, D-UPD-02).

The internal cohort is a LOCAL fact only: a marker file in data/
(data/update_internal.json), created by the owner-only repo script
scripts/mark_internal_install.py. The feed can NAME "internal" in
its cohorts list, but naming the group cannot place any install
in it — only the local marker can. These tests prove that, end to
end, against a signed loopback feed (the test_updates_phase1_gui
pattern: an ephemeral signing key patched into the pinned-key
slots, a fake app root behind the NOVA_APP_ROOT seam, no network
beyond 127.0.0.1).

Engine-only: no Qt needed, nothing skipped headless. The
real-Windows field check is still owed — nothing here claims it.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import io
import json
import os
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

from core import skill_signing  # noqa: E402
from core.health import updater as updater_mod  # noqa: E402
from core.health import updater_policy as policy  # noqa: E402
from core.health import updater_verify as uv  # noqa: E402
from core.health import integrity  # noqa: E402
from core.version import VERSION  # noqa: E402

NEW_VERSION = "6.4.0"
NEW_VERSION_TEXT = 'VERSION = "6.4.0"\n'
OLD_VERSION_TEXT = 'VERSION = "6.2.0"\n'


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_zip(*, seed: bytes) -> bytes:
    """A release zip: core/version.py + signed install manifest
    (the test_phase18_update shape)."""
    manifest = {"format": 1,
                "files": {"core/version.py": _sha_bytes(
                    NEW_VERSION_TEXT.encode("utf-8"))}}
    manifest_bytes = json.dumps(manifest, sort_keys=True,
                                separators=(",", ":")).encode("utf-8")
    sig = skill_signing.sign_message(seed, manifest_bytes)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("core/version.py", NEW_VERSION_TEXT)
        zf.writestr("install_manifest.json", manifest_bytes)
        zf.writestr("install_manifest.json.sig",
                    base64.b64encode(sig).decode("ascii"))
    return buf.getvalue()


def _canonical(manifest: dict) -> bytes:
    return json.dumps(manifest, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


class _FeedServer:
    """A loopback feed: /updates.json (+ .sig) and the release zip."""

    def __init__(self):
        self.routes: dict[str, bytes] = {}
        self._srv: http.server.HTTPServer | None = None

    def serve_manifest(self, manifest: dict, *, seed: bytes | None,
                       zip_bytes: bytes | None = None):
        raw = _canonical(manifest)
        self.routes["/updates.json"] = raw
        if seed is not None:
            sig = skill_signing.sign_message(seed, raw)
            self.routes["/updates.json.sig"] = base64.b64encode(sig)
        elif "/updates.json.sig" in self.routes:
            del self.routes["/updates.json.sig"]
        if zip_bytes is not None:
            self.routes["/vyuk-update.zip"] = zip_bytes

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


class InternalMarkerTests(unittest.TestCase):
    """The marker itself: round-trip, fail-closed, no opt-in."""

    def test_marker_round_trip_and_unmark(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            self.assertFalse(policy.is_internal_install(data_dir))
            result = policy.set_internal_install(True, data_dir)
            self.assertTrue(result.get("ok"))
            self.assertTrue(policy.is_internal_install(data_dir))
            # The marker holds no identity: no install id, no
            # account, no machine fingerprint — just the boolean
            # plus a timestamp.
            raw = json.loads(
                (data_dir / "update_internal.json").read_text(
                    encoding="utf-8"))
            self.assertIs(raw.get("internal"), True)
            self.assertNotIn("install_id", raw)
            self.assertNotIn("user", raw)
            self.assertNotIn("machine", raw)
            self.assertTrue(policy.set_internal_install(
                False, data_dir).get("ok"))
            self.assertFalse(policy.is_internal_install(data_dir))
            self.assertFalse(
                (data_dir / "update_internal.json").exists())

    def test_malformed_marker_is_not_internal(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "update_internal.json").write_text(
                "not json at all", encoding="utf-8")
            self.assertFalse(policy.is_internal_install(data_dir))
            (data_dir / "update_internal.json").write_text(
                json.dumps({"internal": False}), encoding="utf-8")
            self.assertFalse(policy.is_internal_install(data_dir))
            (data_dir / "update_internal.json").write_text(
                json.dumps({"internal": "yes"}), encoding="utf-8")
            self.assertFalse(policy.is_internal_install(data_dir))

    def test_opt_in_still_refuses_internal(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            self.assertFalse(policy.set_cohort_opt_in(
                "internal", True, data_dir).get("ok"))
            self.assertEqual(policy.opted_in_cohorts(data_dir), [])

    def test_opted_in_cohorts_never_returns_internal(self):
        # Even a hand-edited update_cohorts.json listing
        # "internal" must not leak it into the opt-in list: the
        # only path into internal is the marker.
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "update_cohorts.json").write_text(
                json.dumps({"cohorts": ["internal", "early"]}),
                encoding="utf-8")
            self.assertEqual(policy.opted_in_cohorts(data_dir),
                             ["early"])

    def test_rollout_eligible_internal_path(self):
        manifest = {"version": NEW_VERSION, "rollout_pct": 0,
                    "cohorts": ["internal"]}
        got = policy.rollout_eligible(manifest, "abc123",
                                      opted_in=[],
                                      is_internal=True)
        self.assertTrue(got["eligible"])
        self.assertEqual(got["cohort"], "internal")
        self.assertIn("internal", got["reason"])
        # Same manifest, no marker: not offered.
        self.assertFalse(policy.rollout_eligible(
            manifest, "abc123", opted_in=[],
            is_internal=False)["eligible"])
        # Internal does not leak into other cohorts.
        early_only = {"version": NEW_VERSION, "rollout_pct": 0,
                      "cohorts": ["early"]}
        self.assertFalse(policy.rollout_eligible(
            early_only, "abc123", opted_in=[],
            is_internal=True)["eligible"])

    def test_feed_fields_cannot_grant_internal(self):
        # A feed that tries to grant internal by naming the
        # install, or by inventing a grant field, changes nothing
        # for an install without the marker — rollout_eligible
        # takes no such input, and check() supplies is_internal
        # only from the local marker.
        manifest = {"version": NEW_VERSION, "rollout_pct": 0,
                    "cohorts": ["internal"],
                    "internal": True,
                    "grant_internal": True,
                    "internal_installs": ["abc123"],
                    "owner_install_id": "abc123"}
        got = policy.rollout_eligible(manifest, "abc123",
                                      opted_in=[],
                                      is_internal=False)
        self.assertFalse(got["eligible"])

    def test_revoked_beats_internal(self):
        manifest = {"version": NEW_VERSION, "rollout_pct": 0,
                    "cohorts": ["internal"], "revoked": True}
        got = policy.rollout_eligible(manifest, "abc123",
                                      opted_in=[],
                                      is_internal=True)
        self.assertFalse(got["eligible"])
        self.assertTrue(got["revoked"])


class InternalCheckTests(unittest.TestCase):
    """The real check() against a signed loopback feed."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="updates_phase2_int_")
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
        self.feed = _FeedServer()
        self.addCleanup(self.feed.stop)
        self.base_url = self.feed.start()
        self.zip_bytes = _build_zip(seed=self.seed)

    def _restore_env(self, old):
        if old is None:
            os.environ.pop("NOVA_APP_ROOT", None)
        else:
            os.environ["NOVA_APP_ROOT"] = old

    def _manifest(self, **overrides) -> dict:
        manifest = {
            "version": NEW_VERSION,
            "url": f"{self.base_url}/vyuk-update.zip",
            "sha256": _sha_bytes(self.zip_bytes),
            "notes": "Test release notes.",
        }
        manifest.update(overrides)
        return manifest

    def _check(self, manifest: dict):
        self.feed.serve_manifest(manifest, seed=self.seed,
                                 zip_bytes=self.zip_bytes)
        return updater_mod.check(
            feed_url=f"{self.base_url}/updates.json")

    def _mark_internal(self, on=True):
        self.assertTrue(policy.set_internal_install(
            on, self.root / "data").get("ok"))

    def test_internal_install_is_offered_internal_cohort(self):
        self._mark_internal(True)
        result = self._check(self._manifest(
            rollout_pct=0, cohorts=["internal"]))
        self.assertEqual(result.get("state"), "available", result)
        self.assertEqual(result.get("cohort"), "internal")
        self.assertIn("internal", result.get("rollout_reason", ""))

    def test_non_internal_install_is_not_offered(self):
        result = self._check(self._manifest(
            rollout_pct=0, cohorts=["internal"]))
        self.assertEqual(result.get("state"), "not_offered", result)
        self.assertIsNone(result.get("cohort"))

    def test_feed_cannot_grant_internal_over_check(self):
        # The feed's most aggressive grant attempt: every
        # plausible field, aimed at this install's id.
        install = policy.install_id(self.root / "data")
        result = self._check(self._manifest(
            rollout_pct=0, cohorts=["internal"],
            internal=True, grant_internal=True,
            internal_installs=[install],
            owner_install_id=install))
        self.assertEqual(result.get("state"), "not_offered", result)

    def test_internal_install_still_subject_to_revocation(self):
        self._mark_internal(True)
        result = self._check(self._manifest(
            rollout_pct=0, cohorts=["internal"], revoked=True))
        self.assertEqual(result.get("state"), "revoked", result)

    def test_internal_install_up_to_date_when_current(self):
        self._mark_internal(True)
        result = self._check(self._manifest(
            version=VERSION, rollout_pct=0,
            cohorts=["internal"]))
        self.assertEqual(result.get("state"), "up_to_date", result)


class NoVoiceOrSettingsPathTests(unittest.TestCase):
    """No voice tool and no Settings surface may set the marker.

    The enforcement is by absence of callers: the only writer is
    set_internal_install, called only by the owner-only repo
    script. This test greps the voice and GUI trees for any
    reference to the marker writer/reader/file and fails if one
    appears — a future wiring that adds one must update this test
    deliberately, not silently.
    """

    def test_no_voice_or_gui_reference_to_internal_marker(self):
        hits = []
        for rel in (ROOT / "core").rglob("wave*_voice_tools.py"):
            hits += _grep(rel, ("set_internal_install",
                                "is_internal_install",
                                "update_internal.json"))
        hits += _grep(ROOT / "core" / "update_voice_tools.py",
                      ("set_internal_install",
                       "is_internal_install",
                       "update_internal.json"))
        for rel in (ROOT / "gui").rglob("*.py"):
            hits += _grep(rel, ("set_internal_install",
                                "is_internal_install",
                                "update_internal.json"))
        self.assertEqual(hits, [], hits)


def _grep(path: Path, needles) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    return [f"{path}:{n}" for n in needles if n in text]


class OwnerScriptTests(unittest.TestCase):
    """The exact owner command, run as a subprocess."""

    def test_script_marks_and_unmarks(self):
        script = ROOT / "scripts" / "mark_internal_install.py"
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp) / "data"
            run = subprocess.run(
                [sys.executable, str(script), "--data-dir",
                 str(data_dir)],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertTrue(policy.is_internal_install(data_dir))
            self.assertIn("internal install", run.stdout)
            run = subprocess.run(
                [sys.executable, str(script), "--data-dir",
                 str(data_dir), "--remove"],
                capture_output=True, text=True, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertFalse(policy.is_internal_install(data_dir))


if __name__ == "__main__":
    unittest.main()
