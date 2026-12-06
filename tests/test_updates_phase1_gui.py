"""Updates Phase 1 — GUI handler states over a loopback feed
(U-03/U-13, D-UPD-03).

Each check() state is produced by the REAL engine against a
signed loopback feed (the test_phase18_update pattern: an
ephemeral signing key patched into the pinned-key slots, a fake
app root behind the NOVA_APP_ROOT seam, no network beyond
127.0.0.1) and then driven through the REAL Settings handler
`BrainServicesMixin._on_update_check_completed` on a bare
mixin instance with real offscreen Qt widgets — the same seam
the test_loophole_batch6 About-card tests use. The handler is
never stubbed: the branching, the wording, the Download-button
choice and the _update_info clearing are all exercised.

Qt tests skip without PySide6 (the standing optional-dependency
skip); the engine half (check() states) runs anywhere. The
real-Windows field check is still owed — nothing here claims it.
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
from core.health import updater as updater_mod  # noqa: E402
from core.health import updater_rollback  # noqa: E402
from core.health import updater_stage  # noqa: E402
from core.health import updater_verify as uv  # noqa: E402
from core.health import integrity  # noqa: E402
from core.update_voice_tools import check_for_updates  # noqa: E402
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


def setUpModule():
    """Synthesise the voice_assistant.* alias (the
    test_loophole_batch6 shape) and import the GUI mixin under
    Qt, so the real handler can run headless."""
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


def _build_zip(*, seed: bytes) -> bytes:
    """A release zip: core/version.py + signed install manifest
    (the test_phase18_update shape)."""
    manifest = {"format": 1,
                "files": {"core/version.py": _sha_bytes(
                    NEW_VERSION_TEXT.encode("utf-8"))}}
    manifest_bytes = json.dumps(manifest, sort_keys=True,
                                separators=(",", ":")).encode("utf-8")
    pub = skill_signing.public_key_from_seed(seed)
    sig = skill_signing.sign_message(seed, manifest_bytes)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("core/version.py", NEW_VERSION_TEXT)
        zf.writestr("install_manifest.json", manifest_bytes)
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


def _canonical(manifest: dict) -> bytes:
    return json.dumps(manifest, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


class _FeedServer:
    """A loopback feed: /updates.json (+ .sig) and optionally
    the release zip. Routes are set per test."""

    def __init__(self):
        self.routes: dict[str, bytes] = {}
        self._srv: http.server.HTTPServer | None = None

    def serve_manifest(self, manifest: dict, *, seed: bytes | None,
                       zip_bytes: bytes | None = None):
        raw = _canonical(manifest)
        self.routes["/updates.json"] = raw
        if seed is not None:
            sig = skill_signing.sign_message(seed, raw)
            self.routes["/updates.json.sig"] = base64.b64encode(
                sig)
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


class UpdateGuiHandlerTests(unittest.TestCase):
    """Every check() state through the real GUI handler."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="updates_phase1_gui_")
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
        self.feed = _FeedServer()
        self.addCleanup(self.feed.stop)
        self.base_url = self.feed.start()
        self.zip_bytes = _build_zip(seed=self.seed)

    def _restore_env(self, old):
        if old is None:
            os.environ.pop("NOVA_APP_ROOT", None)
        else:
            os.environ["NOVA_APP_ROOT"] = old

    # ------------------------------------------------------- helpers
    def _manifest(self, **overrides) -> dict:
        manifest = {
            "version": NEW_VERSION,
            "url": f"{self.base_url}/vyuk-update.zip",
            "sha256": _sha_bytes(self.zip_bytes),
            "notes": "Test release notes.",
        }
        manifest.update(overrides)
        return manifest

    def _check(self, manifest: dict | None, *, sign=True):
        """Run the real check() against the loopback feed."""
        if manifest is not None:
            self.feed.serve_manifest(
                manifest, seed=self.seed if sign else None,
                zip_bytes=self.zip_bytes)
        return updater_mod.check(
            feed_url=f"{self.base_url}/updates.json")

    def _drive(self, result: dict, *, had_staged=False):
        """Drive the real handler with a check() result. Returns
        the mixin so tests can read its widgets."""
        if BrainServicesMixin is None:
            raise unittest.SkipTest(
                "BrainServicesMixin unavailable (no Qt/GUI import)")
        mixin = BrainServicesMixin()
        mixin.update_label = _QLabel("")
        mixin.btn_updates = _QPushButton("Check for updates")
        mixin.btn_rollback = _QPushButton("Roll back")
        mixin.btn_discard_update = _QPushButton("Discard")
        mixin._update_info = None
        mixin._update_busy = True
        mixin._update_had_staged = had_staged
        state = str(result.get("state") or "error")
        BrainServicesMixin._on_update_check_completed(
            mixin, state, json.dumps(result))
        return mixin

    def _voice_line(self, result: dict) -> str:
        """The voice tool's line for the same check() result."""
        with mock.patch.object(updater_mod, "check",
                               return_value=result):
            return check_for_updates()

    # ------------------------------------------------------- states
    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_available_offers_download(self):
        result = self._check(self._manifest())
        self.assertEqual(result.get("state"), "available", result)
        self.assertIsNot(result.get("applies"), False)
        mixin = self._drive(result)
        self.assertEqual(
            mixin.update_label.text(),
            f"VYUK {NEW_VERSION} is available (you have "
            f"{VERSION}). Test release notes.")
        self.assertEqual(mixin.btn_updates.text(),
                         f"Download VYUK {NEW_VERSION}")
        self.assertEqual(mixin._update_info.get("version"),
                         NEW_VERSION)

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_available_applies_false_is_stepping_stone(self):
        result = self._check(self._manifest(min_version="6.3.5"))
        self.assertEqual(result.get("state"), "available", result)
        self.assertIs(result.get("applies"), False)
        mixin = self._drive(result)
        self.assertIn("needs VYUK 6.3.5 first",
                      mixin.update_label.text())
        self.assertIn("install that one, then this one",
                      mixin.update_label.text())
        # U-13: no Download button for a version that cannot apply.
        self.assertEqual(mixin.btn_updates.text(),
                         "Check for updates")
        self.assertIsNone(mixin._update_info)

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_up_to_date(self):
        result = self._check(self._manifest(version=VERSION))
        self.assertEqual(result.get("state"), "up_to_date", result)
        mixin = self._drive(result)
        self.assertEqual(
            mixin.update_label.text(),
            f"You're up to date — VYUK {VERSION} is the latest "
            "build.")
        self.assertEqual(mixin.btn_updates.text(),
                         "Check for updates")
        self.assertIsNone(mixin._update_info)

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_not_offered_no_download(self):
        result = self._check(self._manifest(rollout_pct=0))
        self.assertEqual(result.get("state"), "not_offered", result)
        mixin = self._drive(result)
        label = mixin.update_label.text()
        self.assertIn(
            f"VYUK {NEW_VERSION} exists but it isn't offered to "
            "this install yet", label)
        self.assertIn("rolling out to 0% of installs", label)
        self.assertNotIn("Couldn't check", label)
        self.assertEqual(mixin.btn_updates.text(),
                         "Check for updates")
        self.assertIsNone(mixin._update_info)
        # D-UPD-03: GUI and voice agree word for word — EXCEPT
        # the Phase 3 (5b) pointer: the GUI line adds "You can
        # join early updates below…" (the checkbox is on this
        # card); the voice line carries no such pointer.
        self.assertEqual(
            label,
            self._voice_line(result)
            + " You can join early updates below to get new "
              "versions sooner.")

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_revoked_without_staged(self):
        result = self._check(self._manifest(revoked=True))
        self.assertEqual(result.get("state"), "revoked", result)
        mixin = self._drive(result, had_staged=False)
        label = mixin.update_label.text()
        self.assertIn(f"VYUK {NEW_VERSION} was pulled back", label)
        self.assertIn("was pulled back", label)
        self.assertNotIn("discarded", label)
        self.assertNotIn("Couldn't check", label)
        self.assertEqual(mixin.btn_updates.text(),
                         "Check for updates")
        self.assertIsNone(mixin._update_info)
        self.assertEqual(label, self._voice_line(result))

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_revoked_with_staged_discards_and_offers_rollback(self):
        # Stage 6.4.0 first, and fabricate a 6.2.0 backup so a
        # rollback applies.
        self.feed.serve_manifest(
            self._manifest(), seed=self.seed,
            zip_bytes=self.zip_bytes)
        staged = updater_stage.download_and_stage({
            "version": NEW_VERSION,
            "url": f"{self.base_url}/vyuk-update.zip",
            "sha256": _sha_bytes(self.zip_bytes),
            "notes": "test"})
        self.assertEqual(staged.get("state"), "staged", staged)
        backup = (self.root / "data" / "update_backup" / "6.2.0"
                  / "core")
        backup.mkdir(parents=True)
        (backup / "version.py").write_text(
            OLD_VERSION_TEXT, encoding="utf-8")
        self.assertTrue(
            updater_rollback.rollback_available().get("available"))
        # The revoked check discards the staged copy itself.
        result = self._check(self._manifest(revoked=True))
        self.assertEqual(result.get("state"), "revoked", result)
        self.assertIsNone(updater_mod.pending_update())
        self.assertFalse(
            (self.root / "data" / "update_staging"
             / NEW_VERSION).is_dir())
        mixin = self._drive(result, had_staged=True)
        label = mixin.update_label.text()
        self.assertIn(f"VYUK {NEW_VERSION} was pulled back", label)
        self.assertIn("The downloaded copy was discarded — nothing "
                      "will be installed on restart.", label)
        self.assertIn("You can roll back to the previous build "
                      "below.", label)
        # The rollback button is offered; Discard is hidden
        # (nothing is staged any more).
        self.assertFalse(mixin.btn_rollback.isHidden())
        self.assertEqual(mixin.btn_rollback.text(),
                         "Roll back to VYUK 6.2.0")
        self.assertTrue(mixin.btn_discard_update.isHidden())

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_untrusted_never_repeats_feed(self):
        result = self._check(self._manifest(), sign=False)
        self.assertEqual(result.get("state"), "untrusted", result)
        mixin = self._drive(result)
        label = mixin.update_label.text()
        self.assertIn("couldn't trust the update feed", label)
        self.assertIn("signature didn't verify", label)
        self.assertNotIn(NEW_VERSION, label)
        self.assertEqual(mixin.btn_updates.text(),
                         "Check for updates")
        self.assertEqual(label, self._voice_line(result))

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_no_feed(self):
        result = updater_mod.check(feed_url="")
        self.assertEqual(result.get("state"), "no_feed", result)
        mixin = self._drive(result)
        self.assertEqual(
            mixin.update_label.text(),
            "No update feed is configured for this build, so I "
            "can't check.")

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_error_transport_names_cause_and_next_step(self):
        # A closed loopback port: a genuine transport failure.
        import socket as _socket
        probe = _socket.socket()
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]
        probe.close()
        result = updater_mod.check(
            feed_url=f"http://127.0.0.1:{dead_port}/updates.json")
        self.assertEqual(result.get("state"), "error", result)
        mixin = self._drive(result)
        label = mixin.update_label.text()
        self.assertIn("Couldn't check for updates", label)
        self.assertIn("couldn't read the update feed", label)
        self.assertIn("Check your connection and try again.", label)

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_error_policy_refusal_gets_no_connection_advice(self):
        # A policy refusal is not a transport failure: the
        # detail stands alone, with no invented next step.
        result = {"state": "error",
                  "message": "updates paused by power/network "
                             "policy (metered connection)",
                  "current_version": VERSION}
        mixin = self._drive(result)
        label = mixin.update_label.text()
        self.assertIn("Couldn't check for updates", label)
        self.assertIn("paused by power/network policy", label)
        self.assertNotIn("Check your connection", label)

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_stale_offer_cleared_by_later_check(self):
        # A previous "available" result must not survive a later
        # check that says otherwise — otherwise the button would
        # stage a version the feed no longer offers.
        result = self._check(self._manifest(version=VERSION))
        mixin = self._drive(result)
        mixin._update_info = {"version": NEW_VERSION,
                              "url": "http://127.0.0.1/x.zip",
                              "sha256": "0" * 64}
        BrainServicesMixin._on_update_check_completed(
            mixin, "up_to_date", json.dumps(result))
        self.assertIsNone(mixin._update_info)
        self.assertEqual(mixin.btn_updates.text(),
                         "Check for updates")

    @unittest.skipUnless(_QT, "Qt unavailable")
    def test_staged_line_shows_discard(self):
        self.feed.serve_manifest(
            self._manifest(), seed=self.seed,
            zip_bytes=self.zip_bytes)
        staged = updater_stage.download_and_stage({
            "version": NEW_VERSION,
            "url": f"{self.base_url}/vyuk-update.zip",
            "sha256": _sha_bytes(self.zip_bytes),
            "notes": "test"})
        self.assertEqual(staged.get("state"), "staged", staged)
        if BrainServicesMixin is None:
            raise unittest.SkipTest(
                "BrainServicesMixin unavailable (no Qt/GUI import)")
        mixin = BrainServicesMixin()
        mixin.update_label = _QLabel("")
        mixin.btn_updates = _QPushButton("Check for updates")
        mixin.btn_rollback = _QPushButton("Roll back")
        mixin.btn_discard_update = _QPushButton("Discard")
        mixin._update_info = {"version": NEW_VERSION}
        mixin._update_busy = True
        BrainServicesMixin._on_update_stage_completed(
            mixin, "staged", "")
        self.assertEqual(
            mixin.update_label.text(),
            f"VYUK {NEW_VERSION} is downloaded — restart VYUK "
            "to install it.")
        self.assertEqual(mixin.btn_updates.text(),
                         "Ready to install on restart")
        self.assertFalse(mixin.btn_updates.isEnabled())
        # The Discard button is visible while a staged update
        # awaits restart.
        self.assertFalse(mixin.btn_discard_update.isHidden())


if __name__ == "__main__":
    unittest.main()
