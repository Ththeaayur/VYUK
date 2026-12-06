"""Updates Phase 3 — download hardening, engine half (U-06 disk
preflight, U-12 progress / pause / cancel, U-11 metered gate).

The loopback-feed harness is the test_updates_phase1_gui shape
(ephemeral signing key patched into the pinned-key slots, a fake
app root behind the NOVA_APP_ROOT seam, no network beyond
127.0.0.1) plus a trickling zip server: it serves the release zip
in small chunks with delays and honours Range, so a download is
slow enough to pause / cancel / watch mid-flight. Engine-only
tests need no Qt. The real-Windows field check is still owed —
nothing here claims it.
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
import time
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
from core.version import VERSION  # noqa: E402

NEW_VERSION = "6.4.0"
NEW_VERSION_TEXT = 'VERSION = "6.4.0"\n'
OLD_VERSION_TEXT = 'VERSION = "6.2.0"\n'

# A trickle slow enough to pause / cancel mid-flight: 64 KiB
# every 50 ms is ~1.3 MB/s, so a 3 MB zip takes ~2.3 s.
TRICKLE_CHUNK = 64 * 1024
TRICKLE_DELAY = 0.05
TRICKLE_FILLER = 3 * 1024 * 1024
# The exact-size preflight needs a zip whose need (3x its size)
# clears the 128 MiB floor: a 48 MB zip needs ~144 MB.
BIG_FILLER = 48 * 1024 * 1024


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


class _FeedServer:
    """A loopback zip server: counts hits, serves the zip in
    trickle chunks, honours Range (206 + Content-Range), and
    can omit Content-Length (unknown-size mode). Records every
    zip request as (range_start_or_None, bytes_written)."""

    def __init__(self):
        self.routes: dict[str, bytes] = {}
        self.hits: dict[str, int] = {}
        self.zip_requests: list = []
        self.no_content_length = False
        self._srv: http.server.ThreadingHTTPServer | None = None

    def serve_zip(self, zip_bytes: bytes):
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
                total = len(body)
                start = 0
                status = 200
                range_hdr = self.headers.get("Range")
                if range_hdr and range_hdr.startswith("bytes="):
                    try:
                        start = int(range_hdr[6:].split("-")[0])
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
    feed, shared by the engine-level tests. The fixture declares
    an UNMETERED connection: this Linux cell has no metered
    detector (always "unknown"), and Phase 3 refuses downloads
    on unknown unless acknowledged — these tests say unmetered
    explicitly instead of relying on the old fails-open."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="updates_phase3_")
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
        # This cell's own disk is nearly full (~21 MB free), which
        # is below the 128 MiB floor — so the fixture also declares
        # ample disk (1 GB). The disk tests below override this
        # stub with their own values; the other tests are about
        # progress / pause / cancel / metered, not disk.
        patcher = mock.patch.object(
            resilience_power_mod, "disk_free_bytes",
            lambda path: 1024 * 1024 * 1024)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Deterministic progress state per test (the snapshot is
        # module-level and would otherwise carry the last test's
        # terminal state).
        updater_stage._set_progress(
            state="idle", downloaded=0, total=None, version=None,
            started_at=None)
        updater_stage._pause_event.clear()
        updater_stage._cancel_event.clear()
        self.feed = _FeedServer()
        self.addCleanup(self.feed.stop)
        self.base_url = self.feed.start()
        self.zip_bytes = _build_zip(seed=self.seed,
                                    filler_bytes=TRICKLE_FILLER)
        self.feed.serve_zip(self.zip_bytes)

    def _restore_env(self, old):
        if old is None:
            os.environ.pop("NOVA_APP_ROOT", None)
        else:
            os.environ["NOVA_APP_ROOT"] = old

    def _info(self, zip_bytes: bytes | None = None) -> dict:
        data = zip_bytes if zip_bytes is not None else self.zip_bytes
        return {"version": NEW_VERSION,
                "url": f"{self.base_url}/vyuk-update.zip",
                "sha256": _sha_bytes(data), "notes": "test"}

    def _data(self) -> Path:
        return self.root / "data"

    def _part_path(self) -> Path:
        return (self._data() / "update_staging" / "download"
                / f"nova-update-{NEW_VERSION}.zip.part")

    def _zip_path(self) -> Path:
        return (self._data() / "update_staging" / "download"
                / f"nova-update-{NEW_VERSION}.zip")

    def _marker_path(self) -> Path:
        return self._data() / "update_staging" / "staged.json"

    def _run_in_thread(self, fn):
        """Run fn() on a worker thread; returns (thread, box)
        where box gets {"result": ...} (or {"error": ...})."""
        box: dict = {}

        def _target():
            try:
                box["result"] = fn()
            except Exception as exc:  # noqa: BLE001 — surfaced below
                box["error"] = exc

        thread = threading.Thread(target=_target, daemon=True)
        thread.start()
        return thread, box

    def _wait_for(self, predicate, *, timeout=15.0,
                  what="condition"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = predicate()
            if value:
                return value
            time.sleep(0.05)
        self.fail(f"timed out waiting for {what}")


# ---------------------------------------------------------------------------
# Human-readable bytes (refusal messages)
# ---------------------------------------------------------------------------

class HumanBytesTests(unittest.TestCase):
    def test_human_bytes(self):
        cases = {0: "0 bytes", 512: "512 bytes", 1024: "1 KB",
                 1536: "1.5 KB", 28 * 1024 * 1024: "28 MB",
                 135 * 1024 * 1024: "135 MB",
                 1300 * 1024 * 1024: "1.3 GB"}
        for raw, want in cases.items():
            self.assertEqual(updater_stage._human_bytes(raw), want,
                             raw)


# ---------------------------------------------------------------------------
# Metered state (U-11, route (ii))
# ---------------------------------------------------------------------------

class MeteredStateTests(unittest.TestCase):
    def _set_policy(self, metered):
        patcher = mock.patch.object(
            power_policy_mod, "current_policy",
            lambda: _policy_with_metered(metered))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_metered(self):
        self._set_policy(True)
        self.assertEqual(updater_policy_mod.metered_state(), "metered")

    def test_unmetered(self):
        self._set_policy(False)
        self.assertEqual(updater_policy_mod.metered_state(),
                         "unmetered")

    def test_unknown(self):
        self._set_policy(None)
        self.assertEqual(updater_policy_mod.metered_state(), "unknown")

    def test_unreadable_policy_is_unknown_not_a_guess(self):
        patcher = mock.patch.object(
            power_policy_mod, "current_policy",
            side_effect=RuntimeError("no policy"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.assertEqual(updater_policy_mod.metered_state(), "unknown")


# ---------------------------------------------------------------------------
# Disk preflight (U-06)
# ---------------------------------------------------------------------------

class DiskPreflightTests(_FakeRootBase):
    def _stub_free(self, n):
        patcher = mock.patch.object(
            resilience_power_mod, "disk_free_bytes",
            lambda path: n)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_floor_refusal_names_need_vs_free_and_opens_no_socket(self):
        self._stub_free(1024)
        result = updater_stage.download_and_stage(self._info())
        self.assertEqual(result.get("state"), "error", result)
        message = result.get("message", "")
        # Floor: .part (0 bytes) + 128 MiB.
        self.assertIn("128 MB", message, message)
        self.assertIn("1 KB", message, message)
        self.assertEqual(
            self.feed.hits.get("/vyuk-update.zip", 0), 0,
            "a low-disk refusal must not open a socket to the zip")
        self.assertFalse(self._part_path().exists(),
                         "no .part may be created by a refused download")

    def test_sufficient_space_proceeds_and_stages(self):
        self._stub_free(1024 * 1024 * 1024)
        result = updater_stage.download_and_stage(self._info())
        self.assertEqual(result.get("state"), "staged", result)
        self.assertTrue(self._marker_path().is_file())
        self.assertEqual(self._zip_path().stat().st_size,
                         len(self.zip_bytes))

    def test_exact_size_refusal_after_headers_before_any_body_byte(self):
        big_zip = _build_zip(seed=self.seed,
                             filler_bytes=BIG_FILLER)
        self.feed.serve_zip(big_zip)
        # 135 MB clears the 128 MiB floor but not the exact need
        # (remaining + 2x total = 3x the ~48 MB zip, ~144 MB).
        self._stub_free(135 * 1024 * 1024)
        result = updater_stage.download_and_stage(
            self._info(big_zip))
        self.assertEqual(result.get("state"), "error", result)
        message = result.get("message", "")
        need = updater_stage._human_bytes(3 * len(big_zip))
        self.assertIn(need, message, message)
        self.assertIn("135 MB", message, message)
        # Headers were fetched (one GET) but no body byte was
        # written: the .part was never even opened.
        self.assertEqual(
            self.feed.hits.get("/vyuk-update.zip", 0), 1)
        self.assertFalse(self._part_path().exists(),
                         "an exact-size refusal writes no .part")

    def test_unknown_size_above_the_floor_proceeds(self):
        self.feed.no_content_length = True
        self._stub_free(1024 * 1024 * 1024)
        result = updater_stage.download_and_stage(self._info())
        self.assertEqual(result.get("state"), "staged", result)

    def test_unreadable_free_space_fails_open(self):
        patcher = mock.patch.object(
            resilience_power_mod, "disk_free_bytes",
            side_effect=OSError("cannot stat this volume"))
        patcher.start()
        self.addCleanup(patcher.stop)
        result = updater_stage.download_and_stage(self._info())
        self.assertEqual(result.get("state"), "staged", result)


# ---------------------------------------------------------------------------
# Progress (U-12): callback + snapshot
# ---------------------------------------------------------------------------

class ProgressTests(_FakeRootBase):
    def test_callback_monotonic_ending_at_full_size(self):
        seen: list = []

        def _cb(downloaded, total, state):
            seen.append((downloaded, total, state))

        result = updater_stage.download_and_stage(
            self._info(), on_progress=_cb)
        self.assertEqual(result.get("state"), "staged", result)
        self.assertTrue(seen, "the callback must fire at least once")
        downloaded = [s[0] for s in seen]
        self.assertEqual(downloaded, sorted(downloaded),
                         "callback byte counts must be monotonic")
        self.assertEqual(downloaded[-1], len(self.zip_bytes),
                         "the callback must end at the full size")
        self.assertEqual(seen[-1][2], "done",
                         "the last callback state must be 'done'")
        self.assertTrue(all(s[1] == len(self.zip_bytes)
                            for s in seen),
                        "total must be the zip size once known")
        self.assertEqual(seen[0][0], 0,
                         "the first callback reports 0 bytes")

    def test_snapshot_readable_mid_download_from_another_thread(self):
        thread, box = self._run_in_thread(
            lambda: updater_stage.download_and_stage(self._info()))
        try:
            samples = []

            def _poll():
                snap = updater_stage.download_progress()
                samples.append((snap["downloaded"],
                                snap["total"], snap["state"]))
                return (snap["state"] == "downloading"
                        and snap["downloaded"] > 0)

            self._wait_for(_poll, timeout=15.0,
                           what="snapshot to show downloading > 0")
            self.assertEqual(samples[-1][1], len(self.zip_bytes))
            self.assertEqual(samples[-1][2], "downloading")
            self.assertEqual(updater_stage.download_progress()
                             ["version"], NEW_VERSION)
            self.assertIsNotNone(
                updater_stage.download_progress()["started_at"])
            downloaded = [s[0] for s in samples]
            self.assertEqual(downloaded, sorted(downloaded),
                             "snapshot byte counts must be monotonic")
            self.assertTrue(
                any(0 < d < len(self.zip_bytes) for d in downloaded),
                "a mid-download snapshot must show a partial count")
        finally:
            updater_stage.cancel_download()
            thread.join(timeout=15)
        self.assertFalse(thread.is_alive(), "download thread stuck")
        self.assertEqual(box.get("result", {}).get("state"),
                         "cancelled", box)


# ---------------------------------------------------------------------------
# Pause / resume (U-12)
# ---------------------------------------------------------------------------

class PauseResumeTests(_FakeRootBase):
    def test_pause_freezes_writes_resume_completes_with_right_sha(self):
        thread, box = self._run_in_thread(
            lambda: updater_stage.download_and_stage(self._info()))
        try:
            self._wait_for(
                lambda: updater_stage.download_progress()
                ["downloaded"] > 0,
                timeout=15.0, what="download to start")
            paused = updater_stage.pause_download()
            self.assertTrue(paused.get("ok"), paused)
            # The snapshot flips to "paused" only once the loop
            # actually suspends (after the in-flight chunk lands)
            # — that, not the pause call, is the moment no more
            # bytes may be written.
            self._wait_for(
                lambda: updater_stage.download_progress()
                ["state"] == "paused",
                timeout=10.0, what="snapshot to report paused")
            part_size = self._part_path().stat().st_size
            self.assertGreater(part_size, 0)
            time.sleep(1.0)
            self.assertEqual(
                self._part_path().stat().st_size, part_size,
                "no further bytes may be written while paused")
            self.assertEqual(
                updater_stage.download_progress()["downloaded"],
                part_size)
            resumed = updater_stage.resume_download()
            self.assertEqual(resumed.get("state"), "downloading",
                             resumed)
        finally:
            thread.join(timeout=20)
        self.assertFalse(thread.is_alive(), "download thread stuck")
        result = box.get("result", {})
        self.assertEqual(result.get("state"), "staged", result)
        self.assertEqual(
            updater_stage._sha256_of(self._zip_path()),
            _sha_bytes(self.zip_bytes),
            "a paused-then-resumed download must stage the right bytes")
        self.assertTrue(self._marker_path().is_file())


# ---------------------------------------------------------------------------
# Cancel (U-12): KEEP the .part for resume (plan default)
# ---------------------------------------------------------------------------

class CancelTests(_FakeRootBase):
    def test_cancel_is_distinct_state_keeps_part_writes_no_marker(self):
        thread, box = self._run_in_thread(
            lambda: updater_stage.download_and_stage(self._info()))
        try:
            self._wait_for(
                lambda: updater_stage.download_progress()
                ["downloaded"] > 0,
                timeout=15.0, what="download to start")
            updater_stage.cancel_download()
        finally:
            thread.join(timeout=15)
        self.assertFalse(thread.is_alive(), "download thread stuck")
        result = box.get("result", {})
        self.assertEqual(result.get("state"), "cancelled", result)
        self.assertNotIn(result.get("state"), ("error", "staged"))
        # The cancelled result carries the bytes downloaded when
        # the loop stopped — the .part on disk must agree.
        self.assertGreater(result.get("downloaded", 0), 0, result)
        self.assertFalse(self._marker_path().exists(),
                         "a cancelled download writes no staged marker")
        self.assertTrue(self._part_path().exists(),
                        "cancel KEEPS the .part for resume")
        part_size = self._part_path().stat().st_size
        self.assertGreater(part_size, 0)
        self.assertEqual(part_size, result.get("downloaded"),
                         "the .part must hold exactly the bytes reported")
        self.assertLess(part_size, len(self.zip_bytes))
        snap = updater_stage.download_progress()
        self.assertEqual(snap["state"], "cancelled")
        self.assertEqual(snap["downloaded"], part_size)

    def test_cancel_then_resume_finishes_with_right_sha(self):
        thread, box = self._run_in_thread(
            lambda: updater_stage.download_and_stage(self._info()))
        self._wait_for(
            lambda: updater_stage.download_progress()["downloaded"]
            > 0,
            timeout=15.0, what="download to start")
        updater_stage.cancel_download()
        thread.join(timeout=15)
        self.assertEqual(box.get("result", {}).get("state"),
                         "cancelled", box)
        part_size = self._part_path().stat().st_size
        self.assertGreater(part_size, 0)
        # A second attempt resumes from the kept .part: the zip
        # request must carry Range starting at the kept size, and
        # the staged zip must hash exactly.
        result = updater_stage.download_and_stage(self._info())
        self.assertEqual(result.get("state"), "staged", result)
        self.assertEqual(
            updater_stage._sha256_of(self._zip_path()),
            _sha_bytes(self.zip_bytes))
        ranges = self._wait_for(
            lambda: [r for r, _sent in self.feed.zip_requests
                     if r is not None],
            timeout=10.0,
            what="server to record the resumed request")
        self.assertEqual(ranges[-1], part_size,
                         "resume must start where the cancel left off")


# ---------------------------------------------------------------------------
# Metered gate (U-11, route (ii))
# ---------------------------------------------------------------------------

class MeteredGateTests(_FakeRootBase):
    def _set_metered(self, metered):
        patcher = mock.patch.object(
            power_policy_mod, "current_policy",
            lambda: _policy_with_metered(metered))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_metered_refuses_before_any_fetch(self):
        self._set_metered(True)
        result = updater_stage.download_and_stage(self._info())
        self.assertEqual(result.get("state"), "error", result)
        self.assertIn("paused", result.get("message", ""), result)
        self.assertEqual(
            self.feed.hits.get("/vyuk-update.zip", 0), 0)

    def test_unknown_refuses_without_acknowledgement(self):
        self._set_metered(None)
        result = updater_stage.download_and_stage(self._info())
        self.assertEqual(result.get("state"), "metered_unknown",
                         result)
        self.assertIn("metered", result.get("message", ""), result)
        self.assertEqual(result.get("metered_state"), "unknown")
        self.assertEqual(
            self.feed.hits.get("/vyuk-update.zip", 0), 0)
        self.assertFalse(self._part_path().exists())

    def test_unknown_proceeds_with_acknowledgement(self):
        self._set_metered(None)
        result = updater_stage.download_and_stage(
            self._info(), allow_on_unknown_metered=True)
        self.assertEqual(result.get("state"), "staged", result)

    def test_unmetered_proceeds(self):
        self._set_metered(False)
        result = updater_stage.download_and_stage(self._info())
        self.assertEqual(result.get("state"), "staged", result)

    def test_public_wrapper_forwards_acknowledgement(self):
        # The GUI/voice call updater.download_and_stage(), not
        # the stage module directly — the flag must survive it.
        self._set_metered(None)
        refused = updater_mod.download_and_stage(self._info())
        self.assertEqual(refused.get("state"), "metered_unknown",
                         refused)
        allowed = updater_mod.download_and_stage(
            self._info(), allow_on_unknown_metered=True)
        self.assertEqual(allowed.get("state"), "staged", allowed)

    def test_check_is_not_gated_on_unknown(self):
        # check() fetches only the <=256 KiB manifest, so the
        # unknown-metered gate must not stop it (the quiet daily
        # check depends on this); the large download is gated,
        # not the check.
        self._set_metered(None)
        result = updater_mod.check(
            feed_url=f"{self.base_url}/updates.json")
        self.assertNotEqual(result.get("state"), "metered_unknown",
                            result)
        # The loopback feed has no manifest route here, so the
        # check fails on transport — but NOT on metered policy.
        self.assertNotIn("metered", result.get("message", ""), result)


if __name__ == "__main__":
    unittest.main()
