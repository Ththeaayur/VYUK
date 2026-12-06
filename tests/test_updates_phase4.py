"""Updates Phase 4 — apply safety (U-07 first-boot gate, U-08/U-09
reinstall rule, rollback reasons).

Proven here, against a fake app root behind the NOVA_APP_ROOT
seam and a signed loopback feed (the Phase 18 / Phase 3 shape:
ephemeral signing key patched into the pinned-key slots, no
network beyond 127.0.0.1):

(a) a deliberately-broken update (contents that pass SHA-256 but
    fail boot — a syntax error, and separately a bad import)
    applies, fails the gate, and the user is back on the old
    version with the notice, the version marked bad, and the
    same feed state never re-offered;
(b) a non-newer staged marker is refused at apply (reinstall
    rule), while a staged newer version applies;
(c) rollback reasons are recorded and shown (engine record,
    startup notice, Settings label, voice line).

Qt tests skip without PySide6 (the standing optional-dependency
skip). The real-Windows field check is still owed — nothing
here claims it.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import base64
import hashlib
import http.server
import io
import json
import shutil
import sys
import tempfile
import threading
import types as _types_mod
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import power_policy as power_policy_mod  # noqa: E402
from core import skill_signing  # noqa: E402
from core.health import integrity  # noqa: E402
from core.health import updater as updater_mod  # noqa: E402
from core.health import updater_apply  # noqa: E402
from core.health import updater_first_boot as first_boot  # noqa: E402
from core.health import updater_records as records  # noqa: E402
from core.health import updater_rollback  # noqa: E402
from core.health import updater_stage  # noqa: E402
from core.health import updater_verify as uv  # noqa: E402
from core.resilience import resilience_power as resilience_power_mod  # noqa: E402
from core.version import VERSION  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication as _QA  # noqa: E402
    from PySide6.QtWidgets import QLabel as _QLabel  # noqa: E402
    from PySide6.QtWidgets import QPushButton as _QPushButton  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QT = False

_APP = None
_VA_SNAPSHOT = {}
BrainServicesMixin = None

NEW_VERSION = "6.4.0"
NEW_VERSION_TEXT = 'VERSION = "6.4.0"\n'
OLD_VERSION_TEXT = 'VERSION = "6.2.0"\n'
# A syntax error that still carries the version string: the
# version file regex reads 6.4.0, the manifest hash matches the
# broken bytes, so SHA-256 and the staged-manifest check both
# pass — only the boot gate can catch it.
BROKEN_VERSION_TEXT = 'VERSION = "6.4.0"\nthis is not python\n'
# A fixed rebuild under the same version number: different bytes,
# different zip sha256, same version.
FIXED_VERSION_TEXT = 'VERSION = "6.4.0"\n# fixed build\n'


def setUpModule():
    """Synthesise the voice_assistant.* alias (the Phase 1
    shape) so the real Settings mixin can run headless."""
    global _APP, _VA_SNAPSHOT, BrainServicesMixin
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    if not _QT:
        return
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    try:
        from gui.window_brain_services import (  # noqa: E402
            BrainServicesMixin as _BSM)
        BrainServicesMixin = _BSM
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        BrainServicesMixin = None


def tearDownModule():
    """Restore the voice_assistant.* modules."""
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        if key not in _VA_SNAPSHOT:
            del sys.modules[key]
    for key, mod in _VA_SNAPSHOT.items():
        sys.modules[key] = mod


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _build_zip(*, seed: bytes, version_text: str = NEW_VERSION_TEXT,
               extra_py: dict | None = None) -> bytes:
    """A release zip: core/version.py (+ any extra .py files)
    and the signed install manifest listing every .py file, so
    the staged-manifest check passes and only the boot gate can
    refuse a broken payload."""
    files = {"core/version.py": version_text.encode("utf-8")}
    for rel, text in (extra_py or {}).items():
        files[rel] = text.encode("utf-8")
    manifest = {"format": 1,
                "files": {rel: _sha_bytes(data)
                          for rel, data in sorted(files.items())}}
    manifest_bytes = json.dumps(manifest, sort_keys=True,
                                separators=(",", ":")).encode("utf-8")
    pub = skill_signing.public_key_from_seed(seed)
    sig = skill_signing.sign_message(seed, manifest_bytes)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel, data in sorted(files.items()):
            zf.writestr(rel, data)
        zf.writestr("install_manifest.json", manifest_bytes)
        zf.writestr("install_manifest.json.sig",
                    base64.b64encode(sig).decode("ascii"))
    return buf.getvalue()


def _unmetered_policy() -> dict:
    """A positively-unmetered policy (the test_gateC shape)."""
    return {"power_source": "ac", "battery_pct": None,
            "charging": None, "metered": False,
            "throttle_watchers": False,
            "throttle_local_inference": False, "watcher_multiplier": 1,
            "local_inference_factor": 1.0, "pause_downloads": False,
            "pause_updates": False,
            "reason": "unmetered connection — downloads allowed"}


class _FeedServer:
    """A loopback server for one manifest + one zip."""

    def __init__(self):
        self.routes: dict[str, bytes] = {}
        self._srv: http.server.ThreadingHTTPServer | None = None

    def serve(self, manifest: dict, seed: bytes, zip_bytes: bytes):
        manifest_bytes = json.dumps(
            manifest, sort_keys=True,
            separators=(",", ":")).encode("utf-8")
        sig = skill_signing.sign_message(seed, manifest_bytes)
        self.routes["/updates.json"] = manifest_bytes
        self.routes["/updates.json.sig"] = base64.b64encode(
            sig)
        self.routes["/vyuk-update.zip"] = zip_bytes

    def start(self) -> str:
        routes = self.routes
        server = self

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

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever,
                         daemon=True).start()
        self._srv = srv
        return f"http://127.0.0.1:{srv.server_address[1]}"

    def stop(self):
        if self._srv is not None:
            self._srv.shutdown()
            self._srv.server_close()
            self._srv = None


class _FakeRootBase(unittest.TestCase):
    """A fake app root behind NOVA_APP_ROOT + a signed loopback
    feed. The fake root pretends to be an older install (6.2.0)
    than the running tree (6.3.0), the Phase 18 shape, so a
    backup whose version file reads 6.2.0 is a rollback target."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="updates_phase4_")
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
        # This cell's disk is nearly full, below the 128 MiB
        # preflight floor — declare ample disk (Phase 3 shape).
        patcher = mock.patch.object(
            resilience_power_mod, "disk_free_bytes",
            lambda path: 1024 * 1024 * 1024)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.feed = _FeedServer()
        self.addCleanup(self.feed.stop)
        self.base_url = self.feed.start()
        self.zip_bytes = _build_zip(seed=self.seed)
        self.feed.serve(self._manifest(), self.seed, self.zip_bytes)

    def _restore_env(self, old):
        if old is None:
            os.environ.pop("NOVA_APP_ROOT", None)
        else:
            os.environ["NOVA_APP_ROOT"] = old

    def _data(self) -> Path:
        return self.root / "data"

    def _info(self, zip_bytes: bytes | None = None) -> dict:
        data = zip_bytes if zip_bytes is not None else self.zip_bytes
        return {"version": NEW_VERSION,
                "url": f"{self.base_url}/vyuk-update.zip",
                "sha256": _sha_bytes(data), "notes": "test"}

    def _manifest(self, zip_bytes: bytes | None = None) -> dict:
        data = zip_bytes if zip_bytes is not None else self.zip_bytes
        return {"version": NEW_VERSION,
                "url": f"{self.base_url}/vyuk-update.zip",
                "sha256": _sha_bytes(data),
                "notes": "Test release notes."}

    def _live_version_text(self) -> str | None:
        path = self.root / "core" / "version.py"
        return path.read_text(encoding="utf-8") \
            if path.is_file() else None

    def _stage_and_apply(self, zip_bytes: bytes | None = None):
        data = zip_bytes if zip_bytes is not None else self.zip_bytes
        self.feed.serve(self._manifest(data), self.seed, data)
        staged = updater_stage.download_and_stage(self._info(data))
        self.assertEqual(staged.get("state"), "staged", staged)
        applied = updater_apply.apply_staged()
        self.assertEqual(applied.get("state"), "applied", applied)
        return applied

    def _hand_stage(self, version: str, version_text: str,
                    sha256: str | None = None):
        """Write a staging dir + marker by hand (no download),
        for the reinstall-rule and bad-apply tests."""
        tree = self._data() / "update_staging" / version
        (tree / "core").mkdir(parents=True)
        (tree / "core" / "version.py").write_text(
            version_text, encoding="utf-8")
        marker = {"version": version,
                  "sha256": sha256 or _sha_bytes(
                      version_text.encode("utf-8")),
                  "notes": "", "staged_at": "2026-12-07T00:00:00+00:00",
                  "files": {"core/version.py": _sha_bytes(
                      version_text.encode("utf-8"))}}
        (self._data() / "update_staging").mkdir(
            parents=True, exist_ok=True)
        (self._data() / "update_staging" / "staged.json").write_text(
            json.dumps(marker), encoding="utf-8")


# ---------------------------------------------------------------------------
# (a) First-boot health gate
# ---------------------------------------------------------------------------

class BrokenUpdateGateTests(_FakeRootBase):
    def test_broken_syntax_update_rolls_back_and_is_marked_bad(self):
        broken_zip = _build_zip(seed=self.seed,
                                version_text=BROKEN_VERSION_TEXT)
        self.feed.serve(self._manifest(broken_zip), self.seed,
                        broken_zip)
        applied = self._stage_and_apply(broken_zip)
        # The swap succeeded — the live tree IS the broken build.
        self.assertEqual(self._live_version_text(),
                         BROKEN_VERSION_TEXT)
        gate = first_boot.run_first_boot_gate(applied)
        self.assertEqual(gate.get("state"), "rolled_back", gate)
        self.assertEqual(gate.get("reason_code"), "would_not_start")
        # Back on the old version, with the plain-words notice.
        self.assertEqual(self._live_version_text(), OLD_VERSION_TEXT)
        notice = records.read_startup_notice()
        self.assertIsNotNone(notice)
        self.assertIn("wouldn't start", notice)
        self.assertIn(NEW_VERSION, notice)
        # The version is marked bad, the backup and the applied
        # record are gone (no second rollback to run), and the
        # next launch applies nothing — no rollback loop.
        self.assertTrue(records.is_version_bad(
            NEW_VERSION, _sha_bytes(broken_zip)))
        self.assertFalse((self._data() / "update_applied.json")
                         .exists())
        self.assertFalse((self._data() / "update_backup").exists()
                         and any((self._data() / "update_backup")
                                 .iterdir()))
        again = updater_apply.apply_staged()
        self.assertEqual(again.get("state"), "none", again)
        self.assertEqual(self._live_version_text(), OLD_VERSION_TEXT)

    def test_broken_import_update_rolls_back_via_smoke_import(self):
        # Syntactically valid, but imports a module that does not
        # exist: the compile check passes, the smoke import fails.
        bad_zip = _build_zip(
            seed=self.seed,
            extra_py={"core/health/updater.py":
                      "import _vyuk_phase4_no_such_module\n"})
        applied = self._stage_and_apply(bad_zip)
        self.assertEqual(self._live_version_text(),
                         NEW_VERSION_TEXT)
        gate = first_boot.run_first_boot_gate(applied)
        self.assertEqual(gate.get("state"), "rolled_back", gate)
        self.assertIn("could not be imported",
                      gate.get("detail", ""))
        self.assertEqual(self._live_version_text(), OLD_VERSION_TEXT)
        self.assertTrue(records.is_version_bad(
            NEW_VERSION, _sha_bytes(bad_zip)))

    def test_good_update_passes_gate(self):
        applied = self._stage_and_apply()
        self.assertEqual(self._live_version_text(),
                         NEW_VERSION_TEXT)
        gate = first_boot.run_first_boot_gate(applied)
        self.assertEqual(gate.get("state"), "ok", gate)
        self.assertEqual(self._live_version_text(),
                         NEW_VERSION_TEXT)
        self.assertFalse(records.is_version_bad(NEW_VERSION))
        self.assertIsNone(records.read_startup_notice())

    def test_gate_fail_open_when_smoke_check_errors(self):
        applied = self._stage_and_apply()
        with mock.patch.object(
                first_boot, "_run_smoke_import",
                return_value={"ok": None,
                              "detail": "smoke import timed out"}):
            gate = first_boot.run_first_boot_gate(applied)
        # An ERRORED check opens the app anyway: no rollback, no
        # bad mark, still on the new version.
        self.assertEqual(gate.get("state"), "ok", gate)
        self.assertEqual(self._live_version_text(),
                         NEW_VERSION_TEXT)
        self.assertFalse(records.is_version_bad(NEW_VERSION))

    def test_gate_fail_open_when_smoke_check_raises(self):
        applied = self._stage_and_apply()
        with mock.patch.object(
                first_boot, "_run_smoke_import",
                side_effect=RuntimeError("subprocess exploded")):
            gate = first_boot.run_first_boot_gate(applied)
        self.assertEqual(gate.get("state"), "ok", gate)
        self.assertEqual(self._live_version_text(),
                         NEW_VERSION_TEXT)

    def test_gate_not_applicable_without_a_fresh_apply(self):
        self.assertEqual(
            first_boot.run_first_boot_gate(None).get("state"),
            "not_applicable")
        self.assertEqual(
            first_boot.run_first_boot_gate(
                {"state": "none"}).get("state"),
            "not_applicable")
        self.assertEqual(
            first_boot.run_first_boot_gate(
                {"state": "rolled_back"}).get("state"),
            "not_applicable")

    def test_bad_version_never_reoffered_from_same_feed_state(self):
        broken_zip = _build_zip(seed=self.seed,
                                version_text=BROKEN_VERSION_TEXT)
        self.feed.serve(self._manifest(broken_zip), self.seed,
                        broken_zip)
        applied = self._stage_and_apply(broken_zip)
        gate = first_boot.run_first_boot_gate(applied)
        self.assertEqual(gate.get("state"), "rolled_back", gate)
        # Same feed state (same version + same zip sha): the
        # feed now says "not offered", never "available".
        result = updater_mod.check(
            feed_url=f"{self.base_url}/updates.json")
        self.assertEqual(result.get("state"), "not_offered", result)
        self.assertTrue(result.get("bad_version"))
        self.assertIn("wouldn't start", result.get("message", ""))
        # Same version, DIFFERENT bytes (a fixed rebuild): a
        # different feed state, offered normally.
        fixed_zip = _build_zip(seed=self.seed,
                               version_text=FIXED_VERSION_TEXT)
        self.feed.serve(self._manifest(fixed_zip), self.seed,
                        fixed_zip)
        result = updater_mod.check(
            feed_url=f"{self.base_url}/updates.json")
        self.assertEqual(result.get("state"), "available", result)
        # And a newer version is offered normally too.
        newer_zip = _build_zip(seed=self.seed,
                               version_text='VERSION = "6.5.0"\n')
        newer_manifest = {"version": "6.5.0",
                          "url": f"{self.base_url}/vyuk-update.zip",
                          "sha256": _sha_bytes(newer_zip),
                          "notes": "newer"}
        self.feed.serve(newer_manifest, self.seed, newer_zip)
        result = updater_mod.check(
            feed_url=f"{self.base_url}/updates.json")
        self.assertEqual(result.get("state"), "available", result)

    def test_stage_refuses_bad_version(self):
        broken_zip = _build_zip(seed=self.seed,
                                version_text=BROKEN_VERSION_TEXT)
        applied = self._stage_and_apply(broken_zip)
        gate = first_boot.run_first_boot_gate(applied)
        self.assertEqual(gate.get("state"), "rolled_back", gate)
        staged = updater_stage.download_and_stage(
            self._info(broken_zip))
        self.assertEqual(staged.get("state"), "error", staged)
        self.assertIn("wouldn't start",
                      staged.get("message", ""))
        self.assertFalse(
            (self._data() / "update_staging" / "staged.json")
            .is_file())

    def test_apply_refuses_bad_staging(self):
        broken_zip = _build_zip(seed=self.seed,
                                version_text=BROKEN_VERSION_TEXT)
        applied = self._stage_and_apply(broken_zip)
        gate = first_boot.run_first_boot_gate(applied)
        self.assertEqual(gate.get("state"), "rolled_back", gate)
        # The bad staging reappears (restored data dir, manual
        # re-download before the next check): apply refuses it.
        self._hand_stage(NEW_VERSION, NEW_VERSION_TEXT,
                         sha256=_sha_bytes(broken_zip))
        result = updater_apply.apply_staged()
        self.assertEqual(result.get("state"), "none", result)
        self.assertFalse(
            (self._data() / "update_staging").exists())
        self.assertEqual(self._live_version_text(), OLD_VERSION_TEXT)


# ---------------------------------------------------------------------------
# (b) Reinstall rule (U-08/U-09)
# ---------------------------------------------------------------------------

class ReinstallRuleTests(_FakeRootBase):
    def test_non_newer_staged_marker_discarded_at_apply(self):
        self._hand_stage("6.1.0", 'VERSION = "6.1.0"\n')
        result = updater_apply.apply_staged()
        self.assertEqual(result.get("state"), "none", result)
        self.assertEqual(result.get("detail"), "stale staging discarded")
        self.assertFalse(
            (self._data() / "update_staging").exists())
        self.assertEqual(self._live_version_text(), OLD_VERSION_TEXT)
        log = (self._data() / "activity.log").read_text(
            encoding="utf-8")
        self.assertIn("discarded stale staging for 6.1.0", log)

    def test_same_version_staged_marker_discarded_at_apply(self):
        # A keep-data reinstall of the RUNNING build over its own
        # staged copy: not newer, discarded, never re-applied.
        self._hand_stage(VERSION, f'VERSION = "{VERSION}"\n')
        result = updater_apply.apply_staged()
        self.assertEqual(result.get("state"), "none", result)
        self.assertFalse(
            (self._data() / "update_staging").exists())
        self.assertEqual(self._live_version_text(), OLD_VERSION_TEXT)

    def test_staged_newer_still_applies(self):
        applied = self._stage_and_apply()
        self.assertEqual(applied.get("state"), "applied", applied)
        self.assertEqual(self._live_version_text(),
                         NEW_VERSION_TEXT)

    def test_stage_refuses_non_newer_before_downloading(self):
        info = {"version": "6.1.0",
                "url": f"{self.base_url}/vyuk-update.zip",
                "sha256": _sha_bytes(self.zip_bytes), "notes": ""}
        result = updater_stage.download_and_stage(info)
        self.assertEqual(result.get("state"), "error", result)
        self.assertIn("not newer", result.get("message", ""))


# ---------------------------------------------------------------------------
# (c) Rollback reasons
# ---------------------------------------------------------------------------

class RollbackReasonTests(_FakeRootBase):
    def test_user_requested_reason_recorded_and_noticed(self):
        applied = self._stage_and_apply()
        self.assertEqual(applied.get("state"), "applied", applied)
        requested = updater_rollback.rollback_to_previous()
        self.assertEqual(requested.get("state"), "rollback_pending",
                         requested)
        self.assertEqual(requested.get("reason_code"),
                         "user_requested")
        self.assertIn("You asked", requested.get("reason", ""))
        restored = updater_apply.apply_staged()
        self.assertEqual(restored.get("state"), "rolled_back",
                         restored)
        self.assertEqual(restored.get("reason_code"),
                         "user_requested")
        self.assertEqual(self._live_version_text(), OLD_VERSION_TEXT)
        record = records.last_rollback()
        self.assertIsNotNone(record)
        self.assertEqual(record.get("reason_code"), "user_requested")
        self.assertEqual(record.get("from_version"), NEW_VERSION)
        self.assertEqual(record.get("to_version"), "6.2.0")
        self.assertIn("You asked", record.get("sentence", ""))
        # The notice is staged once, for main.py to show.
        notice = records.read_and_clear_startup_notice()
        self.assertIsNotNone(notice)
        self.assertIn("You asked", notice)
        self.assertIsNone(records.read_and_clear_startup_notice())

    def test_revoked_reason_recorded(self):
        self._stage_and_apply()
        requested = updater_rollback.rollback_to_previous(
            reason="revoked")
        self.assertEqual(requested.get("reason_code"), "revoked")
        self.assertIn("pulled back", requested.get("reason", ""))
        restored = updater_apply.apply_staged()
        self.assertEqual(restored.get("state"), "rolled_back",
                         restored)
        record = records.last_rollback()
        self.assertEqual(record.get("reason_code"), "revoked")
        self.assertIn("pulled back", record.get("sentence", ""))

    def test_unknown_reason_defaults_to_user_requested(self):
        self._stage_and_apply()
        requested = updater_rollback.rollback_to_previous(
            reason="bogus-reason")
        self.assertEqual(requested.get("reason_code"),
                         "user_requested")

    def test_reason_sentences_cover_all_codes(self):
        for code in records.ROLLBACK_REASONS:
            line = records.rollback_reason_sentence(
                code, from_version="6.4.0", to_version="6.3.0")
            self.assertIn("6.4.0", line, code)
            self.assertIn("6.3.0", line, code)
        self.assertIn("pulled back",
                      records.rollback_reason_sentence(
                          "revoked", from_version="6.4.0",
                          to_version="6.3.0"))
        self.assertIn("wouldn't start",
                      records.rollback_reason_sentence(
                          "would_not_start", from_version="6.4.0",
                          to_version="6.3.0"))
        self.assertIn("interrupted",
                      records.rollback_reason_sentence(
                          "interrupted", from_version="6.4.0",
                          to_version="6.3.0"))
        self.assertIn("couldn't be installed",
                      records.rollback_reason_sentence(
                          "apply_failed", from_version="6.4.0",
                          to_version="6.3.0"))

    def test_interrupted_apply_records_interrupted_reason(self):
        # A leftover "swapping" journal = the previous apply
        # crashed mid-swap; recovery rolls back with reason
        # "interrupted".
        self._stage_and_apply()
        journal = {"phase": "swapping", "version": NEW_VERSION,
                   "from_version": "6.2.0",
                   "backup_dir": f"update_backup/{VERSION}",
                   "inventory": ["core/version.py"]}
        (self._data() / "update_apply.json").write_text(
            json.dumps(journal), encoding="utf-8")
        restored = updater_apply.apply_staged()
        self.assertEqual(restored.get("state"), "rolled_back",
                         restored)
        self.assertEqual(restored.get("reason_code"), "interrupted")
        self.assertEqual(self._live_version_text(), OLD_VERSION_TEXT)
        record = records.last_rollback()
        self.assertEqual(record.get("reason_code"), "interrupted")
        self.assertIn("interrupted", record.get("sentence", ""))

    def test_gate_rollback_records_would_not_start(self):
        broken_zip = _build_zip(seed=self.seed,
                                version_text=BROKEN_VERSION_TEXT)
        applied = self._stage_and_apply(broken_zip)
        gate = first_boot.run_first_boot_gate(applied)
        self.assertEqual(gate.get("state"), "rolled_back", gate)
        record = records.last_rollback()
        self.assertEqual(record.get("reason_code"),
                         "would_not_start")
        self.assertIn("wouldn't start", record.get("sentence", ""))

    def test_voice_rollback_speaks_the_reason(self):
        try:
            from core.wave4f_voice_tools import (  # noqa: E402
                rollback_update)
        except Exception as exc:  # noqa: BLE001 — voice import
            raise unittest.SkipTest(
                f"wave4f voice tools unavailable: {exc}")
        self._stage_and_apply()
        line = rollback_update()
        self.assertIn("Rolling back to version 6.2.0", line, line)
        self.assertIn("You asked", line, line)


# ---------------------------------------------------------------------------
# (c, GUI) Reason label on the Settings About card
# ---------------------------------------------------------------------------

class GuiReasonLabelTests(_FakeRootBase):
    def _mixin(self):
        if BrainServicesMixin is None:
            raise unittest.SkipTest(
                "BrainServicesMixin unavailable (no Qt/GUI import)")
        mixin = BrainServicesMixin()
        mixin.update_label = _QLabel("")
        mixin.btn_updates = _QPushButton("Check for updates")
        mixin.btn_rollback = _QPushButton("Roll back")
        mixin.btn_discard_update = _QPushButton("Discard")
        mixin.update_rollback_reason_label = _QLabel("")
        mixin._update_info = None
        return mixin

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_reason_label_shows_after_recorded_rollback(self):
        records.record_rollback(
            "would_not_start", from_version="6.4.0",
            to_version=VERSION)
        mixin = self._mixin()
        BrainServicesMixin._refresh_update_buttons(mixin)
        label = mixin.update_rollback_reason_label
        self.assertTrue(label.isVisible())
        self.assertIn("wouldn't start", label.text())
        self.assertIn("6.4.0", label.text())

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_reason_label_hidden_without_a_record(self):
        mixin = self._mixin()
        BrainServicesMixin._refresh_update_buttons(mixin)
        self.assertFalse(
            mixin.update_rollback_reason_label.isVisible())

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_reason_label_hidden_when_it_is_stale(self):
        # A rollback that landed on 6.2.0 must not show on a
        # card running 6.3.0 — a later update supersedes it.
        records.record_rollback(
            "would_not_start", from_version="6.4.0",
            to_version="6.2.0")
        mixin = self._mixin()
        BrainServicesMixin._refresh_update_buttons(mixin)
        self.assertFalse(
            mixin.update_rollback_reason_label.isVisible())

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_rollback_click_passes_revoked_reason(self):
        # A backup exists (good apply), and the last check said
        # the running version was pulled back: the request
        # carries reason "revoked" and the label says so.
        self._stage_and_apply()
        mixin = self._mixin()
        mixin._update_info = {"state": "revoked",
                              "version": NEW_VERSION}
        BrainServicesMixin._on_rollback_clicked(mixin)
        self.assertIn("pulled back", mixin.update_label.text(),
                      mixin.update_label.text())
        self.assertIn("restart VYUK", mixin.update_label.text())

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_rollback_click_defaults_to_user_requested(self):
        self._stage_and_apply()
        mixin = self._mixin()
        BrainServicesMixin._on_rollback_clicked(mixin)
        self.assertIn("You asked", mixin.update_label.text(),
                      mixin.update_label.text())


if __name__ == "__main__":
    unittest.main()
