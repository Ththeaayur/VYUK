"""Updates Phase 2 worker 2 — quiet daily check, offer surfaces,
early opt-in, voice U-13 (D-UPD-01/D-UPD-07, U-18, U-20).

The loopback-feed harness is the test_updates_phase1_gui shape
(ephemeral signing key patched into the pinned-key slots, a fake
app root behind the NOVA_APP_ROOT seam, no network beyond
127.0.0.1). Qt tests skip without PySide6; the scheduler tests
skip without APScheduler; the engine half runs anywhere. The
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
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import power_policy as power_policy_mod  # noqa: E402
from core import skill_signing  # noqa: E402
from core.health import updater as updater_mod  # noqa: E402
from core.health import updater_policy as updater_policy_mod  # noqa: E402
from core.health import updater_quiet_check as uqc  # noqa: E402
from core.health import updater_stage  # noqa: E402
from core.health import updater_verify as uv  # noqa: E402
from core.health import integrity  # noqa: E402
from core.update_voice_tools import check_for_updates  # noqa: E402
from core.version import VERSION  # noqa: E402
from core.voice_origin import (  # noqa: E402
    voice_turn,
    voice_turn_active_anywhere,
)

try:
    from PySide6.QtWidgets import QApplication as _QA  # noqa: E402
    from PySide6.QtWidgets import QCheckBox as _QCheckBox  # noqa: E402
    from PySide6.QtWidgets import QLabel as _QLabel  # noqa: E402
    from PySide6.QtWidgets import QPushButton as _QPushButton  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QT = False

try:
    import apscheduler  # noqa: E402,F401
    _APS = True
except Exception:  # noqa: BLE001 — no engine in this interpreter
    _APS = False

_APP = None
_VA_SNAPSHOT = {}
BrainServicesMixin = None
HomeHudMixin = None

NEW_VERSION = "6.4.0"
NEW_VERSION_TEXT = 'VERSION = "6.4.0"\n'
OLD_VERSION_TEXT = 'VERSION = "6.2.0"\n'


def setUpModule():
    """Synthesise the voice_assistant.* alias (the
    test_updates_phase1_gui shape) and import the GUI mixins
    under Qt, so the real handlers can run headless."""
    global _APP, _VA_SNAPSHOT, BrainServicesMixin, HomeHudMixin
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    gui = _types_mod.ModuleType("voice_assistant.gui")
    gui.__path__ = [os.path.join(tree, "gui")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    sys.modules["voice_assistant.gui"] = gui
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
    try:
        from gui.window_home_hud import HomeHudMixin as _HHM  # noqa: E402
        HomeHudMixin = _HHM
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        HomeHudMixin = None


def tearDownModule():
    """Restore the voice_assistant.* modules."""
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        if key not in _VA_SNAPSHOT:
            del sys.modules[key]
    for key, mod in _VA_SNAPSHOT.items():
        sys.modules[key] = mod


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


def _canonical(manifest: dict) -> bytes:
    return json.dumps(manifest, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


class _FeedServer:
    """A loopback feed: /updates.json (+ .sig) and optionally
    the release zip. Counts feed hits (cadence tests)."""

    def __init__(self):
        self.routes: dict[str, bytes] = {}
        self.hits = 0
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
        server = self

        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                server.hits += 1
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


class _FakeRootBase(unittest.TestCase):
    """A fake app root behind NOVA_APP_ROOT + a signed loopback
    feed, shared by the engine-level tests."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="updates_phase2_quiet_")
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
        self.t0 = datetime(2026, 12, 6, 9, 0, tzinfo=timezone.utc)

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

    def _check_fn(self, manifest: dict | None = None, *, sign=True):
        """A check_fn for the quiet/manual check pointed at the
        loopback feed (or a stub returning a fixed result)."""
        if manifest is not None:
            self.feed.serve_manifest(
                manifest, seed=self.seed if sign else None,
                zip_bytes=self.zip_bytes)
        return lambda: updater_mod.check(
            feed_url=f"{self.base_url}/updates.json")

    def _data(self) -> Path:
        return self.root / "data"


# ---------------------------------------------------------------------------
# Voice-turn flag (cross-thread read)
# ---------------------------------------------------------------------------

class VoiceTurnAnywhereTests(unittest.TestCase):
    def test_counter_visible_from_another_thread(self):
        self.assertFalse(voice_turn_active_anywhere())
        seen = {}

        def _in_turn():
            with voice_turn():
                seen["inside"] = voice_turn_active_anywhere()

        thread = threading.Thread(target=_in_turn)
        thread.start()
        thread.join(timeout=5)
        self.assertTrue(seen.get("inside"),
                        "a turn on another thread must be visible here")
        self.assertFalse(voice_turn_active_anywhere())

    def test_nested_turns_and_exception_safety(self):
        with voice_turn():
            self.assertTrue(voice_turn_active_anywhere())
            with voice_turn():
                self.assertTrue(voice_turn_active_anywhere())
            self.assertTrue(voice_turn_active_anywhere())
        self.assertFalse(voice_turn_active_anywhere())
        try:
            with voice_turn():
                raise RuntimeError("boom")
        except RuntimeError:
            pass
        self.assertFalse(voice_turn_active_anywhere(),
                         "an exception inside a turn must not leak the flag")


# ---------------------------------------------------------------------------
# Cadence (U-18)
# ---------------------------------------------------------------------------

class QuietCadenceTests(_FakeRootBase):
    def test_first_quiet_check_fetches_and_second_same_day_does_not(self):
        check_fn = self._check_fn(self._manifest(version=VERSION))
        first = uqc.maybe_quiet_check(now=self.t0, check_fn=check_fn)
        self.assertTrue(first.get("checked"), first)
        self.assertEqual(first.get("state"), "up_to_date", first)
        hits_after_first = self.feed.hits
        self.assertGreaterEqual(hits_after_first, 1)
        second = uqc.maybe_quiet_check(
            now=self.t0 + timedelta(hours=5), check_fn=check_fn)
        self.assertFalse(second.get("checked"), second)
        self.assertFalse(second.get("due"), second)
        self.assertEqual(self.feed.hits, hits_after_first,
                         "no double-fetch in a day")

    def test_quiet_check_due_again_after_a_day(self):
        check_fn = self._check_fn(self._manifest(version=VERSION))
        uqc.maybe_quiet_check(now=self.t0, check_fn=check_fn)
        due, _reason = uqc.quiet_check_due(
            self.t0 + timedelta(hours=24, minutes=1))
        self.assertTrue(due)

    def test_error_check_is_due_again_after_an_hour_not_before(self):
        def _error():
            return {"state": "error",
                    "message": "couldn't read the update feed: down",
                    "current_version": VERSION}

        uqc.maybe_quiet_check(now=self.t0, check_fn=_error)
        due, _reason = uqc.quiet_check_due(
            self.t0 + timedelta(minutes=30))
        self.assertFalse(due, "an error must not burn the day")
        due, _reason = uqc.quiet_check_due(
            self.t0 + timedelta(hours=1, minutes=1))
        self.assertTrue(due)

    def test_manual_check_resets_the_quiet_cadence(self):
        check_fn = self._check_fn(self._manifest(version=VERSION))
        manual = uqc.manual_check(now=self.t0, check_fn=check_fn)
        self.assertFalse(manual.get("cached"), manual)
        self.assertEqual(manual.get("state"), "up_to_date", manual)
        quiet = uqc.maybe_quiet_check(
            now=self.t0 + timedelta(hours=2), check_fn=check_fn)
        self.assertFalse(quiet.get("checked"), quiet)

    def test_manual_check_debounced_within_sixty_seconds(self):
        calls = {"n": 0}

        def _counting():
            calls["n"] += 1
            return {"state": "up_to_date", "version": VERSION,
                    "remote_version": VERSION}

        first = uqc.manual_check(now=self.t0, check_fn=_counting)
        self.assertFalse(first.get("cached"))
        second = uqc.manual_check(
            now=self.t0 + timedelta(seconds=30), check_fn=_counting)
        self.assertTrue(second.get("cached"), second)
        self.assertEqual(calls["n"], 1, "a burst of taps is one fetch")
        third = uqc.manual_check(
            now=self.t0 + timedelta(seconds=61), check_fn=_counting)
        self.assertFalse(third.get("cached"), third)
        self.assertEqual(calls["n"], 2)

    def test_voice_turn_defers_and_records_nothing(self):
        check_fn = self._check_fn(self._manifest(version=VERSION))
        out = uqc.maybe_quiet_check(
            now=self.t0, check_fn=check_fn,
            voice_active_fn=lambda: True)
        self.assertFalse(out.get("checked"), out)
        self.assertIn("voice turn", out.get("reason", ""))
        self.assertFalse((self._data() / "update_last_check.json")
                         .exists(),
                         "a deferred check writes no timestamp")
        self.assertEqual(self.feed.hits, 0, "a deferred check fetches nothing")

    def test_metered_refusal_fetches_nothing_and_records_nothing(self):
        # Phase 0 (U-11): the gate refuses exactly on a positively
        # detected metered connection.
        metered = {"power_source": "ac", "metered": True,
                   "pause_downloads": True, "pause_updates": True,
                   "reason": "metered connection"}
        from core import power_policy as _pp
        check_fn = self._check_fn(self._manifest(version=VERSION))
        with mock.patch.object(_pp, "current_policy",
                               return_value=metered):
            out = uqc.maybe_quiet_check(now=self.t0, check_fn=check_fn)
        self.assertFalse(out.get("checked"), out)
        self.assertTrue(out.get("policy_refused"), out)
        self.assertEqual(self.feed.hits, 0,
                         "a metered quiet check never reads the feed")
        self.assertFalse((self._data() / "update_last_check.json")
                         .exists())

    def test_quiet_check_up_to_date_is_silent_no_offer(self):
        check_fn = self._check_fn(self._manifest(version=VERSION))
        out = uqc.maybe_quiet_check(now=self.t0, check_fn=check_fn)
        self.assertTrue(out.get("checked"))
        self.assertFalse(out.get("offered"))
        self.assertIsNone(uqc.read_offer())
        last = uqc.read_last_check()
        self.assertEqual(last.get("state"), "up_to_date")

    def test_quiet_check_writes_offer_when_available(self):
        check_fn = self._check_fn(self._manifest())
        out = uqc.maybe_quiet_check(now=self.t0, check_fn=check_fn)
        self.assertTrue(out.get("checked"))
        self.assertTrue(out.get("offered"))
        offer = uqc.read_offer()
        self.assertEqual(offer.get("version"), NEW_VERSION)
        self.assertTrue(offer.get("applies"))
        # A later up-to-date check clears the offer.
        uqc.maybe_quiet_check(
            now=self.t0 + timedelta(days=2),
            check_fn=self._check_fn(self._manifest(version=VERSION)))
        self.assertIsNone(uqc.read_offer())

    def test_quiet_check_never_touches_google_auth(self):
        # U-20: no Google / Gemini / OAuth import in the
        # quiet-check module — a future edit cannot silently
        # fuse the update check with sign-in state. Only import
        # lines are scanned: the docstring discusses the rule
        # itself, and prose must not trip the guard.
        text = (ROOT / "core" / "health"
                / "updater_quiet_check.py").read_text(encoding="utf-8")
        imports = [line for line in text.splitlines()
                   if line.startswith(("import ", "from "))]
        joined = "\n".join(imports).lower()
        for needle in ("google", "gemini", "oauth", "gmail",
                       "calendar"):
            self.assertNotIn(needle, joined,
                             f"quiet-check module imports {needle!r}")
        self.assertTrue(imports, "no import lines found to scan")


# ---------------------------------------------------------------------------
# Ledger: one egress line per fetch, none without a fetch (D-LED-1)
# ---------------------------------------------------------------------------

class QuietLedgerTests(_FakeRootBase):
    def test_one_ledger_line_per_fetch_none_without(self):
        from core import record_family as _rf

        calls = []
        check_fn = self._check_fn(self._manifest(version=VERSION))
        with mock.patch.object(
                _rf, "record_egress",
                side_effect=lambda *a, **k: calls.append(a) or "t1"):
            first = uqc.maybe_quiet_check(now=self.t0, check_fn=check_fn)
            self.assertTrue(first.get("checked"))
            self.assertEqual(len(calls), 1, calls)
            self.assertEqual(calls[0][0], "update-feed")
            self.assertEqual(calls[0][1], "update-check")
            second = uqc.maybe_quiet_check(
                now=self.t0 + timedelta(hours=3), check_fn=check_fn)
            self.assertFalse(second.get("checked"))
            self.assertEqual(len(calls), 1,
                             "a skipped quiet check records no egress")


# ---------------------------------------------------------------------------
# Cohort offers over the real check() (early / plain / internal)
# ---------------------------------------------------------------------------

class QuietCohortTests(_FakeRootBase):
    def _state_for(self, manifest):
        return uqc.maybe_quiet_check(
            now=self.t0, check_fn=self._check_fn(manifest))

    def test_early_opt_in_offered_early_only_version(self):
        updater_policy_mod.set_cohort_opt_in("early", True)
        out = self._state_for(self._manifest(
            rollout_pct=0, cohorts=["early"]))
        self.assertTrue(out.get("checked"))
        self.assertEqual(out.get("state"), "available", out)
        self.assertTrue(out.get("offered"))

    def test_plain_install_offered_neither_early_nor_internal(self):
        for cohorts in (["early"], ["internal"]):
            out = self._state_for(self._manifest(
                rollout_pct=0, cohorts=cohorts))
            self.assertEqual(out.get("state"), "not_offered", out)
            self.assertFalse(out.get("offered"))
            # Fresh clock per case: the recorded check is a day old.
            (self._data() / "update_last_check.json").unlink()

    def test_internal_still_offered_internal_only(self):
        updater_policy_mod.set_internal_install(True)
        out = self._state_for(self._manifest(
            rollout_pct=0, cohorts=["internal"]))
        self.assertEqual(out.get("state"), "available", out)
        self.assertTrue(out.get("offered"))

    def test_early_opt_in_not_offered_internal_only(self):
        updater_policy_mod.set_cohort_opt_in("early", True)
        out = self._state_for(self._manifest(
            rollout_pct=0, cohorts=["internal"]))
        self.assertEqual(out.get("state"), "not_offered", out)


# ---------------------------------------------------------------------------
# Voice U-13 + voice early opt-in (wired, not rebuilt)
# ---------------------------------------------------------------------------

class VoiceSteppingStoneTests(_FakeRootBase):
    def test_download_update_refuses_to_stage_below_min_version(self):
        from core.wave4f_voice_tools import download_update

        result = self._check_fn(
            self._manifest(min_version="6.3.5"))()
        self.assertEqual(result.get("state"), "available", result)
        self.assertIs(result.get("applies"), False)
        with mock.patch.object(updater_mod, "check",
                               return_value=result):
            line = download_update()
        self.assertIn("needs version 6.3.5 first", line, line)
        self.assertIn("install that one before this one", line, line)
        # Nothing staged: the stepping-stone line is spoken
        # INSTEAD of the staging refusal.
        self.assertIsNone(updater_mod.pending_update())
        self.assertFalse(
            (self._data() / "update_staging" / NEW_VERSION).exists())

    def test_download_update_still_stages_when_applies(self):
        from core.wave4f_voice_tools import download_update

        self.feed.serve_manifest(
            self._manifest(), seed=self.seed,
            zip_bytes=self.zip_bytes)
        result = {
            "state": "available", "version": NEW_VERSION,
            "url": f"{self.base_url}/vyuk-update.zip",
            "sha256": _sha_bytes(self.zip_bytes),
            "notes": "test", "min_version": None, "applies": True,
            "current_version": VERSION}
        with mock.patch.object(updater_mod, "check",
                               return_value=result):
            line = download_update()
        self.assertIn("Downloaded and staged version 6.4.0", line, line)
        self.assertIn("applies when VYUK restarts", line, line)
        self.assertIsNotNone(updater_mod.pending_update())

    def test_check_for_updates_renders_stepping_stone_from_result(self):
        # The canonical wording, from an already-fetched result —
        # no second feed fetch (check() patched to raise).
        result = {"state": "available", "version": NEW_VERSION,
                  "notes": "Test release notes.",
                  "min_version": "6.3.5", "applies": False,
                  "current_version": VERSION}
        with mock.patch.object(
                updater_mod, "check",
                side_effect=AssertionError("must not fetch again")):
            line = check_for_updates(result)
        self.assertIn("needs version 6.3.5 first", line, line)
        self.assertIn("Test release notes.", line, line)


class VoiceEarlyOptInTests(_FakeRootBase):
    def test_join_early_updates_round_trips_by_voice(self):
        from core.wave4e_voice_tools import join_early_updates

        line = join_early_updates(True)
        self.assertIn("You're on early updates now", line, line)
        self.assertIn("early",
                      updater_policy_mod.opted_in_cohorts())
        line = join_early_updates(False)
        self.assertIn("You're off early updates", line, line)
        self.assertNotIn("early",
                         updater_policy_mod.opted_in_cohorts())

    def test_join_early_updates_is_registered(self):
        from core import wave4e_voice_tools as _w4e

        seen = {}

        class _Registry:
            def register(self, **kwargs):
                seen[kwargs.get("name")] = kwargs.get("handler")

        _w4e.register_all(_Registry())
        self.assertIn("join_early_updates", seen)
        self.assertIs(seen["join_early_updates"],
                      _w4e.join_early_updates)


# ---------------------------------------------------------------------------
# Home line — pure function (gui/room_home, no Qt)
# ---------------------------------------------------------------------------

class HomeUpdateLineTests(unittest.TestCase):
    def test_offered_line(self):
        from gui.room_home import update_line_for

        shown = update_line_for(
            {"version": NEW_VERSION, "applies": True}, None)
        self.assertTrue(shown["visible"])
        self.assertEqual(shown["text"],
                         f"VYUK {NEW_VERSION} is ready — what's new, "
                         "download")
        self.assertEqual(shown["action"], "settings_about")

    def test_stepping_stone_line(self):
        from gui.room_home import update_line_for

        shown = update_line_for(
            {"version": NEW_VERSION, "applies": False,
             "min_version": "6.3.5"}, None)
        self.assertTrue(shown["visible"])
        self.assertIn("needs VYUK 6.3.5 first", shown["text"])
        self.assertIn("install that one, then this one", shown["text"])

    def test_staged_beats_offer(self):
        from gui.room_home import update_line_for

        shown = update_line_for(
            {"version": NEW_VERSION, "applies": True},
            {"version": NEW_VERSION})
        self.assertEqual(
            shown["text"],
            f"VYUK {NEW_VERSION} is downloaded — restart VYUK "
            "to install it.")

    def test_nothing_to_say_is_hidden(self):
        from gui.room_home import update_line_for

        for offer, pending in ((None, None), ({}, None),
                               ({"version": ""}, None)):
            shown = update_line_for(offer, pending)
            self.assertFalse(shown["visible"], (offer, pending))
            self.assertIsNone(shown["text"])
            self.assertIsNone(shown["action"])


# ---------------------------------------------------------------------------
# GUI: Home refresh, check-handler refresh call, early toggle (Qt)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_QT, "Qt unavailable")
class HomeHudUpdateLineTests(_FakeRootBase):
    def _mixin(self):
        if HomeHudMixin is None:
            raise unittest.SkipTest(
                "HomeHudMixin unavailable (no Qt/GUI import)")
        mixin = HomeHudMixin()
        mixin.home_update_line = _QLabel("")
        mixin.visualizer = None
        return mixin

    def test_refresh_shows_offered_line(self):
        self.feed.serve_manifest(
            self._manifest(), seed=self.seed,
            zip_bytes=self.zip_bytes)
        uqc.maybe_quiet_check(
            now=self.t0, check_fn=self._check_fn(self._manifest()))
        mixin = self._mixin()
        HomeHudMixin._refresh_home_update_line(mixin)
        self.assertTrue(mixin.home_update_line.isVisible())
        self.assertIn(f"VYUK {NEW_VERSION} is ready",
                      mixin.home_update_line.text())

    def test_refresh_shows_staged_line(self):
        self.feed.serve_manifest(
            self._manifest(), seed=self.seed,
            zip_bytes=self.zip_bytes)
        staged = updater_stage.download_and_stage({
            "version": NEW_VERSION,
            "url": f"{self.base_url}/vyuk-update.zip",
            "sha256": _sha_bytes(self.zip_bytes),
            "notes": "test"})
        self.assertEqual(staged.get("state"), "staged", staged)
        mixin = self._mixin()
        HomeHudMixin._refresh_home_update_line(mixin)
        self.assertTrue(mixin.home_update_line.isVisible())
        self.assertIn("restart VYUK to install it",
                      mixin.home_update_line.text())

    def test_refresh_hides_when_nothing_offered(self):
        # Phase 5: the line also reads the changelog last-seen
        # record now, so "nothing to say" needs that record
        # controlled too — an up-to-date record, not the real
        # QSettings (whose empty record would show the backlog
        # line under the PF-6 no-skip rule).
        from core import config_spec as _cs
        from core.version import VERSION as _VERSION

        def _get(key, settings=None):
            if key == "changelog/last_seen_version":
                return _VERSION
            if key == "onboarded":
                return True
            return None

        mixin = self._mixin()
        mixin.home_update_line.setVisible(True)
        with mock.patch.object(_cs, "qsettings_get", _get):
            HomeHudMixin._refresh_home_update_line(mixin)
        self.assertFalse(mixin.home_update_line.isVisible())
        self.assertEqual(mixin.home_update_line.text(), "")

    def test_tapping_the_line_opens_about(self):
        from gui.room_home import update_line_for  # noqa: F401
        mixin = self._mixin()
        opened = []
        mixin.show_settings_card = lambda title: opened.append(title)
        HomeHudMixin._on_home_update_line_activated(mixin, "about")
        self.assertEqual(opened, ["About"])
        HomeHudMixin._on_home_update_line_activated(mixin, "other")
        self.assertEqual(opened, ["About"])


@unittest.skipUnless(_QT, "Qt unavailable")
class SettingsEarlyToggleTests(_FakeRootBase):
    def _mixin(self):
        if BrainServicesMixin is None:
            raise unittest.SkipTest(
                "BrainServicesMixin unavailable (no Qt/GUI import)")
        mixin = BrainServicesMixin()
        mixin.chk_early_updates = _QCheckBox("Join early updates")
        mixin.update_label = _QLabel("")
        return mixin

    def test_toggle_round_trips_to_the_cohorts_file(self):
        mixin = self._mixin()
        BrainServicesMixin._on_early_updates_toggled(mixin, True)
        self.assertIn("early",
                      updater_policy_mod.opted_in_cohorts())
        self.assertEqual(mixin.update_label.text(), "")
        BrainServicesMixin._on_early_updates_toggled(mixin, False)
        self.assertNotIn("early",
                         updater_policy_mod.opted_in_cohorts())
        # "internal" is never written by this toggle.
        self.assertNotIn("internal",
                         updater_policy_mod.opted_in_cohorts())

    def test_check_handler_refreshes_the_home_line(self):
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
        mixin._update_had_staged = False
        refreshed = []
        mixin._refresh_home_update_line = (
            lambda: refreshed.append(True))
        result = self._check_fn(self._manifest(version=VERSION))()
        BrainServicesMixin._on_update_check_completed(
            mixin, "up_to_date", json.dumps(result))
        self.assertEqual(refreshed, [True])


# ---------------------------------------------------------------------------
# The daily job on the real engine (APScheduler)
# ---------------------------------------------------------------------------

@unittest.skipUnless(_APS, "APScheduler unavailable")
class QuietJobTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="updates_phase2_job_")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.store = Path(self.tmp) / "jobs.sqlite3"
        from core.desktop import job_scheduler as _js
        self._js = _js
        _js.set_store_path(self.store)
        _js.reset_backend()
        self.addCleanup(self._reset_engine)

    def _reset_engine(self):
        try:
            self._js.stop()
        except Exception:  # noqa: BLE001 — best-effort teardown
            pass
        try:
            self._js.reset_handlers()
        except Exception:  # noqa: BLE001
            pass
        self._js.reset_backend()
        self._js.set_store_path(None)

    def test_ensure_schedules_daily_cron_and_is_idempotent(self):
        first = uqc.ensure_quiet_check_job(timezone="UTC")
        self.assertTrue(first.get("ok"), first)
        self.assertEqual(first.get("job_id"), uqc.QUIET_CHECK_JOB_ID)
        self.assertEqual(first.get("hour"), 9)
        self.assertEqual(first.get("minute"), 0)
        listed = self._js.list_jobs()
        self.assertTrue(listed.get("ok"), listed)
        ids = [j.get("job_id") for j in listed.get("jobs", [])]
        self.assertIn(uqc.QUIET_CHECK_JOB_ID, ids)
        second = uqc.ensure_quiet_check_job(timezone="UTC")
        self.assertFalse(second.get("ok"), second)
        self.assertIn("already set up", second.get("reason", ""))

    def test_scheduled_handler_fires_and_never_raises(self):
        uqc.ensure_quiet_check_job(timezone="UTC")
        # The registered handler, called as the engine would call
        # it: with no feed configured in this process it reports
        # no_feed — and returns a dict, never raises.
        out = uqc.quiet_check_handler(
            {"job_id": uqc.QUIET_CHECK_JOB_ID})
        self.assertIsInstance(out, dict)
        self.assertIn("ok", out)
        cancelled = self._js.cancel(uqc.QUIET_CHECK_JOB_ID)
        self.assertTrue(cancelled.get("ok"), cancelled)

    def test_service_host_starts_the_quiet_check_service(self):
        from core.service_host import ServiceHost

        class _Fake:
            def __init__(self, *a, **k):
                pass

            def start(self, *a, **k):
                return {"ok": True}

            def stop(self, *a, **k):
                return {"ok": True}

        host = ServiceHost(scheduler=_Fake(), engine=_Fake(),
                           hotkey=_Fake(), clipboard=_Fake(),
                           failsafe=_Fake(), wake=_Fake(),
                           audio_manager=_Fake())
        calls = {}

        class _FakeUQC:
            @staticmethod
            def ensure_quiet_check_job():
                calls["job"] = True
                return {"ok": True, "job_id": uqc.QUIET_CHECK_JOB_ID}

            @staticmethod
            def maybe_quiet_check():
                calls["boot"] = True
                return {"checked": False, "reason": "not due"}

        host._real_update_quiet_check = lambda: _FakeUQC
        results = host.start()
        self.assertTrue(results["update_quiet_check"].get("ok"), results)
        self.assertTrue(calls.get("job"))
        import time as _time
        deadline = _time.time() + 5
        while "boot" not in calls and _time.time() < deadline:
            _time.sleep(0.05)
        self.assertTrue(calls.get("boot"),
                        "the boot check runs on a daemon thread")
        stopped = host.stop()
        self.assertTrue(stopped["update_quiet_check"].get("ok"), stopped)


if __name__ == "__main__":
    unittest.main()
