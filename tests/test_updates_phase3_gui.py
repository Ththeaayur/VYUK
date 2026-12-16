"""Updates Phase 3 — GUI half (U-12 progress / pause / cancel,
U-11 metered-unknown branch, voice progress read + refusal text,
Phase 2 follow-ups).

The loopback harness is the test_updates_phase1_gui shape
(ephemeral signing key patched into the pinned-key slots, a fake
app root behind the NOVA_APP_ROOT seam, no network beyond
127.0.0.1) plus the test_updates_phase3_engine trickling zip
server (Range support, hit counting, no-Content-Length mode), so
a download is slow enough to watch / pause / cancel mid-flight.
The REAL Settings handler (BrainServicesMixin) runs on a bare
mixin with real offscreen Qt widgets — the Phase 1/2 seam. The
worker thread's signal is faked only at the emit boundary (a
recording emit); the handler itself is never stubbed.

Qt tests skip without PySide6; the voice half runs anywhere.
The real-Windows field check is still owed — nothing here
claims it.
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
import time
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
from core.health import updater_policy as updater_policy_mod  # noqa: E402
from core.health import updater_stage  # noqa: E402
from core.health import updater_verify as uv  # noqa: E402
from core.health import integrity  # noqa: E402
from core.resilience import resilience_power as resilience_power_mod  # noqa: E402
from core.update_voice_tools import (  # noqa: E402
    check_update_download_progress)
from core.version import VERSION  # noqa: E402

try:
    from PySide6.QtWidgets import QApplication as _QA  # noqa: E402
    from PySide6.QtWidgets import QCheckBox as _QCheckBox  # noqa: E402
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

# The engine trickle: 64 KiB every 50 ms is ~1.3 MB/s, so a
# 3 MB zip takes ~2.3 s — slow enough to pause / cancel / watch.
TRICKLE_CHUNK = 64 * 1024
TRICKLE_DELAY = 0.05
TRICKLE_FILLER = 3 * 1024 * 1024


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


def _build_zip(*, seed: bytes, filler_bytes: int = 0) -> bytes:
    """A release zip: core/version.py + signed install manifest
    (the test_phase18_update shape), plus an optional
    incompressible filler so the download is big / slow."""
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
        if filler_bytes:
            zf.writestr("core/filler.bin", os.urandom(filler_bytes),
                        compress_type=zipfile.ZIP_STORED)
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


def _policy_with_metered(metered) -> dict:
    policy = _unmetered_policy()
    policy["metered"] = metered
    policy["pause_downloads"] = metered is True
    policy["pause_updates"] = metered is True
    policy["reason"] = (
        "metered connection — downloads paused"
        if metered is True else
        "unmetered connection — downloads allowed"
        if metered is False else
        "metered state unknown — downloads allowed")
    return policy


def _canonical(manifest: dict) -> bytes:
    return json.dumps(manifest, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


class _FeedServer:
    """A loopback feed: /updates.json (+ .sig) and the release
    zip, served in trickle chunks with Range support and hit
    counting (the test_updates_phase3_engine shape)."""

    def __init__(self):
        self.routes: dict[str, bytes] = {}
        self.hits: dict[str, int] = {}
        self.zip_requests: list = []
        self.no_content_length = False
        self._srv: http.server.ThreadingHTTPServer | None = None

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
        server = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                server.hits[self.path] = \
                    server.hits.get(self.path, 0) + 1
                body = routes.get(self.path)
                if body is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                # The manifest is served whole, at once; the zip
                # trickles so a download is observable mid-flight.
                if self.path == "/vyuk-update.zip":
                    total = len(body)
                    start = 0
                    status = 200
                    range_hdr = self.headers.get("Range")
                    if range_hdr and range_hdr.startswith("bytes="):
                        try:
                            start = int(
                                range_hdr[6:].split("-")[0])
                        except ValueError:
                            start = 0
                        if start >= total:
                            self.send_response(416)
                            self.end_headers()
                            return
                        body = body[start:]
                        status = 206
                    self.send_response(status)
                    self.send_header("Content-Type",
                                     "application/octet-stream")
                    if not server.no_content_length:
                        self.send_header("Content-Length",
                                         str(len(body)))
                    if status == 206:
                        self.send_header(
                            "Content-Range",
                            f"bytes {start}-{start + len(body) - 1}"
                            f"/{total}")
                    self.end_headers()
                    sent = 0
                    try:
                        while sent < len(body):
                            chunk = body[sent:sent + TRICKLE_CHUNK]
                            self.wfile.write(chunk)
                            self.wfile.flush()
                            sent += len(chunk)
                            if TRICKLE_DELAY:
                                time.sleep(TRICKLE_DELAY)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    finally:
                        server.zip_requests.append(
                            (start if status == 206 else None, sent))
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


class _FakeSignals:
    """A recording stand-in for the window's Qt signals: the
    worker thread emits into these boxes, and the test then
    drives the real handler with the recorded (state, payload)
    on the test thread — the only seam that is faked."""

    def __init__(self):
        self.stage: list = []
        self.check: list = []
        outer = self

        class _Sig:
            def __init__(self, key):
                self.key = key

            def emit(self, state, payload):
                getattr(outer, self.key).append((state, payload))

        self.update_stage_completed = _Sig("stage")
        self.update_check_completed = _Sig("check")


class _FakeRootBase(unittest.TestCase):
    """A fake app root behind NOVA_APP_ROOT + a signed loopback
    feed, shared by the GUI-level tests. The fixture declares
    an UNMETERED connection and ample disk (this cell has no
    metered detector and ~21 MB free on /tmp)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="updates_phase3_gui_")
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
        self._policy_patcher = mock.patch.object(
            power_policy_mod, "current_policy",
            lambda: _unmetered_policy())
        self._policy_patcher.start()
        self.addCleanup(self._policy_patcher.stop)
        patcher = mock.patch.object(
            resilience_power_mod, "disk_free_bytes",
            lambda path: 1024 * 1024 * 1024)
        patcher.start()
        self.addCleanup(patcher.stop)
        updater_stage._set_progress(
            state="idle", downloaded=0, total=None, version=None,
            started_at=None)
        updater_stage._pause_event.clear()
        updater_stage._cancel_event.clear()
        # The dual-copy seam (see _va_patch below): the GUI
        # worker thread imports through voice_assistant.*, which
        # is a SECOND copy of the core.health tree — patch it
        # identically, or the worker reads the real (unknown)
        # metered policy and the real disk.
        self._va_patch()
        self.feed = _FeedServer()
        self.addCleanup(self.feed.stop)
        self.base_url = self.feed.start()
        self.zip_bytes = _build_zip(seed=self.seed,
                                    filler_bytes=TRICKLE_FILLER)
        self.feed.serve_manifest(self._manifest(), seed=self.seed,
                                 zip_bytes=self.zip_bytes)
        self._mixins = []
        self.addCleanup(self._stop_mixin_timers)

    def _restore_env(self, old):
        if old is None:
            os.environ.pop("NOVA_APP_ROOT", None)
        else:
            os.environ["NOVA_APP_ROOT"] = old

    def _stop_mixin_timers(self):
        for mixin in self._mixins:
            try:
                BrainServicesMixin._stop_update_progress_timer(mixin)
            except Exception:  # noqa: BLE001 — teardown
                pass

    def _va_patch(self):
        """Patch the voice_assistant.* copies of the modules the
        GUI worker thread uses, identically to the core.* ones
        above. The voice_assistant.* alias (setUpModule) loads a
        second copy of the core tree: voice_assistant.core.health
        .updater is NOT core.health.updater, and its
        power_policy / disk / pinned-key reads come from the
        voice_assistant copies. In production there is only one
        copy (the app runs as voice_assistant), so this is a
        test-harness artifact, not a product split — but the
        tests must patch the copy the worker actually reads."""
        from voice_assistant.core import gui_facade as _facade
        from voice_assistant.core import power_policy as _va_pp
        from voice_assistant.core.health import (  # noqa: F401
            updater_stage as _va_stage)
        from voice_assistant.core.health import (  # noqa: F401
            updater_verify as _va_uv)
        from voice_assistant.core.health import integrity as _va_int
        from voice_assistant.core.resilience import (  # noqa: F401
            resilience_power as _va_rp)
        self.va_updater = _facade.updater
        self._va_stage = _va_stage
        patcher = mock.patch.object(
            _va_pp, "current_policy",
            lambda: _unmetered_policy())
        patcher.start()
        self.addCleanup(patcher.stop)
        self._va_policy_patcher = patcher
        patcher = mock.patch.object(
            _va_rp, "disk_free_bytes",
            lambda path: 1024 * 1024 * 1024)
        patcher.start()
        self.addCleanup(patcher.stop)
        for mod in (_va_uv, _va_int):
            patcher = mock.patch.object(
                mod, "PINNED_UPDATE_PUBLIC_KEY", self.pub)
            patcher.start()
            self.addCleanup(patcher.stop)
        _va_stage._set_progress(
            state="idle", downloaded=0, total=None, version=None,
            started_at=None)
        _va_stage._pause_event.clear()
        _va_stage._cancel_event.clear()

    def _snap(self) -> dict:
        """The live download snapshot AS THE GUI SEES IT — the
        voice_assistant copy the worker thread writes."""
        return self.va_updater.download_progress()

    def _set_policy(self, metered):
        self._policy_patcher.stop()
        patcher = mock.patch.object(
            power_policy_mod, "current_policy",
            lambda: _policy_with_metered(metered))
        patcher.start()
        self.addCleanup(patcher.stop)
        self._policy_patcher = patcher
        self._va_policy_patcher.stop()
        from voice_assistant.core import power_policy as _va_pp
        patcher = mock.patch.object(
            _va_pp, "current_policy",
            lambda: _policy_with_metered(metered))
        patcher.start()
        self.addCleanup(patcher.stop)
        self._va_policy_patcher = patcher

    def _manifest(self, **overrides) -> dict:
        manifest = {
            "version": NEW_VERSION,
            "url": f"{self.base_url}/vyuk-update.zip",
            "sha256": _sha_bytes(self.zip_bytes),
            "notes": "Test release notes.",
        }
        manifest.update(overrides)
        return manifest

    def _info(self) -> dict:
        return {"version": NEW_VERSION,
                "url": f"{self.base_url}/vyuk-update.zip",
                "sha256": _sha_bytes(self.zip_bytes),
                "notes": "test",
                "current_version": VERSION}

    def _mixin(self):
        """A bare mixin with real offscreen Qt widgets for every
        About-card update control (the Phase 1/2 seam)."""
        if BrainServicesMixin is None:
            raise unittest.SkipTest(
                "BrainServicesMixin unavailable (no Qt/GUI import)")
        mixin = BrainServicesMixin()
        mixin.update_label = _QLabel("")
        mixin.update_progress_label = _QLabel("")
        mixin.btn_updates = _QPushButton("Check for updates")
        mixin.btn_pause_update = _QPushButton("Pause")
        mixin.btn_cancel_update = _QPushButton("Cancel download")
        mixin.btn_download_anyway = _QPushButton("Download anyway")
        mixin.btn_metered_not_now = _QPushButton("Not now")
        mixin.btn_rollback = _QPushButton("Roll back")
        mixin.btn_discard_update = _QPushButton("Discard")
        mixin.chk_early_updates = _QCheckBox("Join early updates")
        mixin._update_info = None
        mixin._update_busy = False
        mixin._update_allow_unknown_metered = False
        mixin._update_progress_timer = None
        mixin.signals = _FakeSignals()
        self._mixins.append(mixin)
        return mixin

    def _start_download(self, mixin):
        """Tap Download for the stored offer; returns the mixin.
        The worker thread emits into mixin.signals.stage."""
        mixin._update_info = self._info()
        mixin._update_busy = False
        BrainServicesMixin._on_updates_clicked(mixin)
        return mixin

    def _wait_for(self, predicate, *, timeout=20.0,
                  what="condition"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")

    def _wait_stage_emit(self, mixin, *, timeout=20.0, after=0):
        """Wait for a NEW stage emit — more than `after`
        emits in total — and return it. `after` matters
        because the box keeps old emits: waiting for
        stage[-1] alone returns a stale emit at once."""
        return self._wait_for(
            lambda: mixin.signals.stage[-1]
            if len(mixin.signals.stage) > after else None,
            timeout=timeout, what="stage emit")

    def _drive_stage(self, mixin, state=None, payload=None):
        """Drive the real stage-completed handler with the
        worker's emitted result (or an explicit one)."""
        if state is None:
            state, payload = mixin.signals.stage[-1]
        BrainServicesMixin._on_update_stage_completed(
            mixin, state, payload)

    def _data(self) -> Path:
        return self.root / "data"

    def _part_path(self) -> Path:
        return (self._data() / "update_staging" / "download"
                / f"nova-update-{NEW_VERSION}.zip.part")

    def _marker_path(self) -> Path:
        return self._data() / "update_staging" / "staged.json"


# ---------------------------------------------------------------------------
# Progress display (U-12)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_QT, "Qt unavailable")
class ProgressDisplayTests(_FakeRootBase):

    def test_label_shows_real_bytes_that_increase(self):
        mixin = self._mixin()
        self._start_download(mixin)
        self._wait_for(
            lambda: self._snap()["downloaded"]
            > 0,
            what="first bytes")
        first = BrainServicesMixin._refresh_update_progress(mixin)
        self.assertEqual(first.get("state"), "downloading", first)
        label = mixin.update_progress_label
        self.assertTrue(label.isVisible())
        self.assertIn("of", label.text())
        self.assertIn(_build_total_text(self.zip_bytes), label.text())
        first_bytes = first["downloaded"]
        self._wait_for(
            lambda: self._snap()["downloaded"]
            > first_bytes + 256 * 1024,
            what="more bytes")
        second = BrainServicesMixin._refresh_update_progress(mixin)
        self.assertGreater(second["downloaded"], first_bytes)
        self.assertIn("of", mixin.update_progress_label.text())
        # Speed + ETA appear once a second of downloading has
        # elapsed with bytes landed (honest computation only) —
        # wait past 1.5 MB (~1.2 s at the trickle rate) first.
        self._wait_for(
            lambda: self._snap()["downloaded"]
            > 1536 * 1024,
            what="past a second of downloading")
        BrainServicesMixin._refresh_update_progress(mixin)
        self.assertIn("/s", mixin.update_progress_label.text())
        self.assertIn("left",
                      mixin.update_progress_label.text())
        self._wait_stage_emit(mixin)
        self._drive_stage(mixin)
        self.assertEqual(
            mixin.update_label.text(),
            f"VYUK {NEW_VERSION} is downloaded — restart VYUK "
            "to install it.")
        # The progress display gives way to the staged line —
        # never both at once.
        self.assertFalse(mixin.update_progress_label.isVisible())
        self.assertFalse(mixin.btn_pause_update.isVisible())
        self.assertFalse(mixin.btn_cancel_update.isVisible())

    def test_size_unknown_wording_when_no_content_length(self):
        self.feed.no_content_length = True
        mixin = self._mixin()
        self._start_download(mixin)
        self._wait_for(
            lambda: self._snap()["downloaded"]
            > 0,
            what="first bytes")
        BrainServicesMixin._refresh_update_progress(mixin)
        label = mixin.update_progress_label.text()
        self.assertIn("size unknown", label)
        self.assertNotIn("%", label)
        self._wait_stage_emit(mixin)
        self._drive_stage(mixin)
        self.assertTrue(self._marker_path().is_file())

    def test_no_progress_ui_when_nothing_downloading(self):
        mixin = self._mixin()
        BrainServicesMixin._refresh_update_progress(mixin)
        self.assertFalse(mixin.update_progress_label.isVisible())
        self.assertFalse(mixin.btn_pause_update.isVisible())
        self.assertFalse(mixin.btn_cancel_update.isVisible())


def _build_total_text(zip_bytes: bytes) -> str:
    """The total-size text the progress line shows for this zip
    (the GUI formatter's rendering of len(zip_bytes))."""
    return BrainServicesMixin._format_update_bytes(len(zip_bytes))


# ---------------------------------------------------------------------------
# Pause / Cancel (U-12)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_QT, "Qt unavailable")
class PauseCancelTests(_FakeRootBase):

    def test_pause_freezes_then_resume_stages(self):
        mixin = self._mixin()
        self._start_download(mixin)
        self._wait_for(
            lambda: self._snap()["downloaded"]
            > 512 * 1024,
            what="half a megabyte")
        BrainServicesMixin._on_pause_update_clicked(mixin)
        self._wait_for(
            lambda: self._snap()["state"]
            == "paused",
            what="paused snapshot")
        BrainServicesMixin._refresh_update_progress(mixin)
        self.assertIn("paused",
                      mixin.update_progress_label.text())
        self.assertEqual(mixin.btn_pause_update.text(), "Resume")
        frozen = self._snap()["downloaded"]
        time.sleep(0.6)
        self.assertEqual(
            self._snap()["downloaded"],
            frozen, "a paused download must not write more bytes")
        BrainServicesMixin._on_pause_update_clicked(mixin)
        self.assertEqual(mixin.btn_pause_update.text(), "Pause")
        self._wait_stage_emit(mixin)
        state, _payload = mixin.signals.stage[-1]
        self.assertEqual(state, "staged", mixin.signals.stage)
        self._drive_stage(mixin)
        self.assertTrue(self._marker_path().is_file())
        self.assertEqual(
            mixin.update_label.text(),
            f"VYUK {NEW_VERSION} is downloaded — restart VYUK "
            "to install it.")

    def test_cancel_keeps_part_and_retap_resumes(self):
        mixin = self._mixin()
        self._start_download(mixin)
        self._wait_for(
            lambda: self._snap()["downloaded"]
            > 512 * 1024,
            what="half a megabyte")
        BrainServicesMixin._on_cancel_update_clicked(mixin)
        self._wait_stage_emit(mixin)
        state, payload = mixin.signals.stage[-1]
        self.assertEqual(state, "cancelled", mixin.signals.stage)
        self._drive_stage(mixin)
        self.assertEqual(mixin.update_label.text(), payload)
        self.assertIn("cancelled", mixin.update_label.text())
        self.assertIn("partial file is kept",
                      mixin.update_label.text())
        self.assertFalse(self._marker_path().exists(),
                         "a cancelled download stages nothing")
        self.assertTrue(self._part_path().exists(),
                        "cancel keeps the .part for resume")
        part_size = self._part_path().stat().st_size
        self.assertGreater(part_size, 0)
        self.assertEqual(mixin.btn_updates.text(),
                         f"Download VYUK {NEW_VERSION}")
        self.assertTrue(mixin.btn_updates.isEnabled())
        self.assertIsNotNone(mixin._update_info,
                             "the offer is kept so re-tapping "
                             "Download resumes from the .part")
        # Re-tap Download: a second zip request resumes from
        # the kept .part (Range) and stages.
        mixin.signals.stage.clear()
        BrainServicesMixin._on_updates_clicked(mixin)
        self._wait_stage_emit(mixin)
        state, _payload = mixin.signals.stage[-1]
        self.assertEqual(state, "staged", mixin.signals.stage)
        self._drive_stage(mixin)
        self.assertTrue(self._marker_path().is_file())
        self._wait_for(
            lambda: len(self.feed.zip_requests) >= 2,
            what="resume request recorded by the feed")
        ranges = [start for start, _sent in self.feed.zip_requests]
        self.assertIn(part_size, ranges,
                      f"the resume request must Range from the "
                      f"kept .part ({part_size} bytes): {ranges}")

    def test_pause_cancel_on_finished_download_is_a_noop(self):
        mixin = self._mixin()
        # The finished state on the GUI-side (voice_assistant)
        # copy — the handlers read that snapshot.
        self._va_stage._set_progress(
            state="done", downloaded=len(self.zip_bytes),
            total=len(self.zip_bytes), version=NEW_VERSION,
            started_at=None)
        BrainServicesMixin._on_pause_update_clicked(mixin)
        BrainServicesMixin._on_cancel_update_clicked(mixin)
        # No error, no label change, no progress UI.
        self.assertEqual(mixin.update_label.text(), "")
        self.assertFalse(mixin.update_progress_label.isVisible())
        self.assertEqual(mixin.signals.stage, [])


# ---------------------------------------------------------------------------
# Metered-unknown branch (U-11)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_QT, "Qt unavailable")
class MeteredUnknownTests(_FakeRootBase):

    def test_not_now_then_anyway(self):
        self._set_policy(None)  # unknown metered state
        mixin = self._mixin()
        self._start_download(mixin)
        self._wait_stage_emit(mixin)
        state, payload = mixin.signals.stage[-1]
        self.assertEqual(state, "metered_unknown",
                         mixin.signals.stage)
        self._drive_stage(mixin)
        # The engine's message verbatim, and the choice offered.
        self.assertEqual(mixin.update_label.text(), payload)
        self.assertIn("couldn't tell if this connection is "
                      "metered", mixin.update_label.text())
        self.assertFalse(mixin.btn_download_anyway.isHidden())
        self.assertFalse(mixin.btn_metered_not_now.isHidden())
        self.assertFalse(mixin.btn_updates.isEnabled())
        self.assertEqual(
            self.feed.hits.get("/vyuk-update.zip", 0), 0,
            "metered_unknown must open no socket to the zip")
        # Not now: back to the pre-download state, still no
        # download started.
        BrainServicesMixin._on_metered_not_now_clicked(mixin)
        self.assertTrue(mixin.btn_download_anyway.isHidden())
        self.assertTrue(mixin.btn_metered_not_now.isHidden())
        self.assertTrue(mixin.btn_updates.isEnabled())
        self.assertEqual(mixin.btn_updates.text(),
                         f"Download VYUK {NEW_VERSION}")
        self.assertEqual(
            self.feed.hits.get("/vyuk-update.zip", 0), 0)
        # A plain re-tap refuses again — never an auto-retry
        # with the flag.
        seen = len(mixin.signals.stage)
        BrainServicesMixin._on_updates_clicked(mixin)
        self._wait_stage_emit(mixin, after=seen)
        state, _payload = mixin.signals.stage[-1]
        self.assertEqual(state, "metered_unknown")
        self.assertEqual(
            self.feed.hits.get("/vyuk-update.zip", 0), 0)
        self._drive_stage(mixin)
        # "Download anyway": the explicit confirmation — the
        # download now runs and stages.
        seen = len(mixin.signals.stage)
        BrainServicesMixin._on_metered_download_anyway_clicked(
            mixin)
        self._wait_stage_emit(mixin, after=seen)
        state, _payload = mixin.signals.stage[-1]
        self.assertEqual(state, "staged", mixin.signals.stage)
        self.assertGreaterEqual(
            self.feed.hits.get("/vyuk-update.zip", 0), 1)
        self._drive_stage(mixin)
        self.assertTrue(self._marker_path().is_file())
        self.assertEqual(
            mixin.update_label.text(),
            f"VYUK {NEW_VERSION} is downloaded — restart VYUK "
            "to install it.")

    def test_anyway_then_other_failure_shows_that_failure(self):
        # "Download anyway" followed by a 404 zip: the failure
        # shown is the download failure — never a loop back to
        # the metered prompt.
        self._set_policy(None)
        self.feed.routes["/vyuk-update.zip"] = None
        del self.feed.routes["/vyuk-update.zip"]
        mixin = self._mixin()
        self._start_download(mixin)
        self._wait_stage_emit(mixin)
        self.assertEqual(mixin.signals.stage[-1][0],
                         "metered_unknown")
        self._drive_stage(mixin)
        seen = len(mixin.signals.stage)
        BrainServicesMixin._on_metered_download_anyway_clicked(
            mixin)
        self._wait_stage_emit(mixin, after=seen)
        state, payload = mixin.signals.stage[-1]
        self.assertEqual(state, "error", mixin.signals.stage)
        self.assertNotIn("metered", payload)
        self._drive_stage(mixin)
        self.assertIn("didn't finish", mixin.update_label.text())
        self.assertTrue(mixin.btn_download_anyway.isHidden(),
                        "no metered prompt after a real failure")


# ---------------------------------------------------------------------------
# Voice: progress read + refusal text (4a/4b)
# ---------------------------------------------------------------------------

class VoiceProgressTests(_FakeRootBase):

    def _line_for_snapshot(self, snap):
        with mock.patch.object(
                updater_mod, "download_progress",
                return_value=dict(snap)):
            return check_update_download_progress()

    def test_idle(self):
        line = self._line_for_snapshot(
            {"state": "idle", "downloaded": 0, "total": None,
             "version": None, "started_at": None})
        self.assertIn("No update download is running", line)

    def test_downloading_with_real_numbers(self):
        line = self._line_for_snapshot(
            {"state": "downloading",
             "downloaded": 1536 * 1024,
             "total": 3 * 1024 * 1024,
             "version": NEW_VERSION,
             "started_at": None})
        self.assertIn("downloading", line)
        self.assertIn("1.5 MB", line)
        self.assertIn("3 MB", line)
        self.assertIn("50%", line)

    def test_downloading_size_unknown(self):
        line = self._line_for_snapshot(
            {"state": "downloading", "downloaded": 1024 * 1024,
             "total": None, "version": NEW_VERSION,
             "started_at": None})
        self.assertIn("size unknown", line)
        self.assertIn("1 MB", line)

    def test_paused_cancelled_done_states(self):
        paused = self._line_for_snapshot(
            {"state": "paused", "downloaded": 1024,
             "total": 2048, "version": NEW_VERSION,
             "started_at": None})
        self.assertIn("paused", paused)
        self.assertIn("1 KB", paused)
        cancelled = self._line_for_snapshot(
            {"state": "cancelled", "downloaded": 1024,
             "total": 2048, "version": NEW_VERSION,
             "started_at": None})
        self.assertIn("cancelled", cancelled)
        self.assertIn("partial file is kept", cancelled)
        done = self._line_for_snapshot(
            {"state": "done", "downloaded": 2048, "total": 2048,
             "version": NEW_VERSION, "started_at": None})
        self.assertIn("finished downloading", done)

    def test_speed_and_eta_only_when_honest(self):
        import datetime as _dt
        started = (_dt.datetime.now(_dt.timezone.utc)
                   - _dt.timedelta(seconds=10)).isoformat(
                       timespec="seconds")
        line = self._line_for_snapshot(
            {"state": "downloading", "downloaded": 1024 * 1024,
             "total": 10 * 1024 * 1024, "version": NEW_VERSION,
             "started_at": started})
        self.assertIn("/s", line)
        self.assertIn("left", line)
        # No started_at: no speed, no ETA — never invented.
        line = self._line_for_snapshot(
            {"state": "downloading", "downloaded": 1024 * 1024,
             "total": 10 * 1024 * 1024, "version": NEW_VERSION,
             "started_at": None})
        self.assertNotIn("/s", line)
        self.assertNotIn("left", line)

    def test_live_read_mid_download(self):
        box: dict = {}

        def _run():
            box["result"] = updater_stage.download_and_stage(
                self._info())

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        try:
            self._wait_for(
                lambda: updater_stage.download_progress()
                ["downloaded"] > 0,
                what="first bytes")
            line = check_update_download_progress()
            self.assertIn("downloading", line)
            self.assertIn("of", line)
        finally:
            thread.join(timeout=20)
        self.assertEqual(box.get("result", {}).get("state"),
                         "staged", box)

    def test_tool_is_registered(self):
        from core import update_voice_tools as _uvt

        seen = {}

        class _Reg:
            def register(self, **kwargs):
                seen[kwargs["name"]] = kwargs

        _uvt.register_all(_Reg())
        self.assertIn("check_update_download_progress", seen)
        self.assertIs(seen["check_update_download_progress"]
                      ["handler"], check_update_download_progress)


class VoiceRefusalTests(_FakeRootBase):
    """download_update (4b): \"message\" is read first, and the
    new states are spoken in plain words."""

    def _download_line(self, *, check_result, staged):
        from core.wave4f_voice_tools import download_update
        with mock.patch.object(updater_mod, "check",
                               return_value=check_result):
            with mock.patch.object(
                    updater_mod, "download_and_stage",
                    return_value=staged):
                return download_update()

    def _available(self):
        return {"state": "available", "applies": True,
                "version": NEW_VERSION,
                "url": f"{self.base_url}/vyuk-update.zip",
                "sha256": _sha_bytes(self.zip_bytes)}

    def test_metered_unknown_spoken_not_autoconfirmed(self):
        message = ("couldn't tell if this connection is metered, "
                   "so the update hasn't started downloading yet "
                   "— downloading on a metered connection can use "
                   "up your data. Download anyway, or wait until "
                   "you're on an unmetered connection.")
        line = self._download_line(
            check_result=self._available(),
            staged={"state": "metered_unknown",
                    "message": message, "metered_state": "unknown"})
        self.assertEqual(line, message)

    def test_cancelled_spoken_with_kept_part(self):
        line = self._download_line(
            check_result=self._available(),
            staged={"state": "cancelled",
                    "message": "update download cancelled — the "
                               "partial file is kept so you can "
                               "resume it later",
                    "version": NEW_VERSION,
                    "downloaded": 1024, "total": 2048})
        self.assertIn("cancelled", line)
        self.assertIn("partial file is kept", line)

    def test_low_disk_refusal_spoken_verbatim(self):
        message = ("not enough free disk space to download VYUK "
                   f"{NEW_VERSION} — you need 128 MB free, you "
                   "have 1 KB")
        line = self._download_line(
            check_result=self._available(),
            staged={"state": "error", "message": message})
        self.assertIn(message, line)
        self.assertIn("staging failed", line)

    def test_message_beats_detail_and_error(self):
        line = self._download_line(
            check_result=self._available(),
            staged={"state": "error", "message": "the message",
                    "detail": "the detail", "error": "the error"})
        self.assertIn("the message", line)
        self.assertNotIn("the detail", line)
        self.assertNotIn("the error", line)

    def test_detail_fallback_when_no_message(self):
        line = self._download_line(
            check_result=self._available(),
            staged={"state": "error", "detail": "the old detail"})
        self.assertIn("the old detail", line)


# ---------------------------------------------------------------------------
# Phase 2 follow-ups (5a/5b)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_QT, "Qt unavailable")
class FollowUpTests(_FakeRootBase):

    def test_checkbox_rereads_cohorts_file_on_refresh(self):
        mixin = self._mixin()
        mixin.chk_early_updates.setChecked(False)
        updater_policy_mod.set_cohort_opt_in("early", True)
        BrainServicesMixin._refresh_early_updates_checkbox(mixin)
        self.assertTrue(mixin.chk_early_updates.isChecked(),
                        "a voice join while Settings is open must "
                        "show on the next card refresh")
        updater_policy_mod.set_cohort_opt_in("early", False)
        BrainServicesMixin._refresh_early_updates_checkbox(mixin)
        self.assertFalse(mixin.chk_early_updates.isChecked())

    def test_not_offered_branch_points_at_early_checkbox(self):
        mixin = self._mixin()
        mixin._update_info = None
        mixin._update_busy = True
        result = {"state": "not_offered", "version": NEW_VERSION,
                  "message": "rolling out to 0% of installs",
                  "current_version": VERSION}
        BrainServicesMixin._on_update_check_completed(
            mixin, "not_offered", json.dumps(result))
        label = mixin.update_label.text()
        self.assertIn("isn't offered to this install yet", label)
        self.assertIn("You can join early updates below to get "
                      "new versions sooner.", label)
        self.assertIsNone(mixin._update_info)
        self.assertEqual(mixin.btn_updates.text(),
                         "Check for updates")


if __name__ == "__main__":
    unittest.main()
