"""Phase 3 slice A — first-run downloads made honest.

Covers the download surface the plan's Phase 3 gates name:
- download_file() transport: resume, cancel, mirror retry,
  integrity mismatch, preflight refusal, metered refusal
  (core/voice/local_assets_proxy.py);
- the Whisper ears fetch gates: metered refusal + disk
  preflight before faster-whisper constructs its model, and
  the honest skip when the model size is unmeasured
  (core/voice/local_assets_whisper.py);
- the shared refusal wording + metered honesty line
  (core/resilience/resilience_power.py, core/power_policy.py);
- the Home download card's Phase 3 rows: the real failure
  text (not a generic line), the ears total claimed only for
  the measured `small` model, the metered honesty line, and
  Cancel/Retry calling the real seams (gui/window_home_hud.py).

No network, no real weights: the transport is driven by a
fake opener response and the Whisper construction by a fake
faster_whisper module. Nothing here scans data/ (the 2.38 GB
GGUF .part in the worktree is never read) and no test starts
a real download.
"""

import os
import pathlib
import sys
import tempfile
import types as _types_mod
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Lab has no PortAudio: stub sounddevice (mirrors the Phase 2 suites).
try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001 — lab has no PortAudio
    _fake_sd = _types_mod.ModuleType("sounddevice")
    sys.modules["sounddevice"] = _fake_sd

from core import power_policy as power_policy_mod  # noqa: E402
from core.resilience import resilience_power as rp_mod  # noqa: E402
from core.voice import local_assets_proxy as proxy_mod  # noqa: E402
from core.voice import local_assets_whisper as whisper_mod  # noqa: E402


def _metered_policy(metered):
    """A current_policy() dict with the given metered verdict."""
    return {
        "power_source": "ac", "battery_pct": None, "charging": None,
        "metered": metered, "throttle_watchers": False,
        "throttle_local_inference": False, "watcher_multiplier": 1,
        "local_inference_factor": 1.0,
        "pause_downloads": metered is True,
        "pause_updates": metered is True,
        "reason": ("metered connection — downloads paused"
                   if metered is True else
                   "unmetered connection — downloads allowed"),
    }


class _FakeResp:
    """A urllib response stand-in: status, Content-Length, chunks."""

    def __init__(self, chunks, status=200, total=None, headers=None):
        self._chunks = list(chunks)
        self.status = status
        self._total = total
        self.headers = _FakeHeaders(total, headers)

    def read(self, n=-1):
        if not self._chunks:
            return b""
        return self._chunks.pop(0)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeHeaders:
    def __init__(self, total, extra=None):
        self._total = total
        self._extra = {str(k).lower(): v for k, v in (extra or {}).items()}

    def get(self, name, default=None):
        if name.lower() == "content-length" and self._total is not None:
            return str(self._total)
        return self._extra.get(name.lower(), default)


def _never_open(req, opener, timeout):
    raise AssertionError("no socket should have opened")


# ---------------------------------------------------------------------
# Transport: download_file / _download_once
# ---------------------------------------------------------------------

class DownloadTransportTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._orig_policy = power_policy_mod.current_policy
        self.addCleanup(setattr, power_policy_mod, "current_policy",
                        self._orig_policy)
        power_policy_mod.current_policy = (
            lambda: _metered_policy(False))
        self._orig_free = rp_mod.disk_free_bytes
        self.addCleanup(setattr, rp_mod, "disk_free_bytes",
                        self._orig_free)
        rp_mod.disk_free_bytes = lambda path: 10 ** 12
        self.lines = []

    def _dest(self, name="fixture.bin"):
        return Path(self._tmp.name) / name

    def _dl(self, url, dest, label="fixture asset"):
        return proxy_mod.download_file(
            url, dest, self.lines.append, label=label)

    def test_resume_continues_from_part(self):
        """A .part with bytes + a 206 reply appends; the file lands
        whole and the lines say Resuming."""
        dest = self._dest()
        dest.with_suffix(".bin.part").write_bytes(b"AB")
        resp = _FakeResp([b"CDE"], status=206, total=3,
                         headers={"Content-Range": "bytes 2-4/5"})
        with mock.patch.object(proxy_mod, "_open_response",
                               return_value=resp):
            err = self._dl("https://example.invalid/fixture.bin", dest)
        self.assertIsNone(err, f"resume failed: {err}")
        self.assertEqual(dest.read_bytes(), b"ABCDE")
        self.assertTrue(any("Resuming" in line for line in self.lines),
                        f"no Resuming line in {self.lines}")

    def test_cancel_mid_download_keeps_part(self):
        """Cancel set mid-download stops at the next chunk boundary,
        returns CANCELLED, and keeps the .part as resume state."""
        dest = self._dest()
        event_holder = {}

        class _CancellingResp(_FakeResp):
            def read(self, n=-1):
                chunk = super().read(n)
                if chunk and event_holder.get("event") is not None:
                    event_holder["event"].set()
                return chunk

        import threading
        event = threading.Event()
        event_holder["event"] = event
        resp = _CancellingResp([b"xx", b"yy"], status=200, total=4)
        with mock.patch.object(proxy_mod, "_open_response",
                               return_value=resp):
            err = proxy_mod.download_file(
                "https://example.invalid/fixture.bin", dest,
                self.lines.append, label="fixture asset",
                cancel_event=event)
        self.assertEqual(err, "CANCELLED")
        self.assertFalse(dest.exists())
        part = dest.with_suffix(".bin.part")
        self.assertTrue(part.exists())
        self.assertEqual(part.read_bytes(), b"xx")

    def test_cancel_before_start_writes_nothing(self):
        """An already-set cancel event refuses before any socket."""
        import threading
        event = threading.Event()
        event.set()
        dest = self._dest()
        with mock.patch.object(proxy_mod, "_open_response",
                               side_effect=_never_open):
            err = proxy_mod.download_file(
                "https://example.invalid/fixture.bin", dest,
                self.lines.append, label="fixture asset",
                cancel_event=event)
        self.assertEqual(err, "CANCELLED")
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_suffix(".bin.part").exists())

    def test_mirror_retry_after_primary_failure(self):
        """A dead huggingface.co attempt retries once via
        hf-mirror.com and the file lands; the error is never the
        mirror's."""
        dest = self._dest()

        def _open(req, opener, timeout):
            url = req.full_url
            if "huggingface.co" in url:
                raise urllib.error.URLError("primary down")
            return _FakeResp([b"OK"], status=200, total=2)

        with mock.patch.object(proxy_mod, "_open_response",
                               side_effect=_open):
            err = self._dl(
                "https://huggingface.co/x/fixture.bin", dest)
        self.assertIsNone(err, f"mirror retry failed: {err}")
        self.assertEqual(dest.read_bytes(), b"OK")

    def test_integrity_mismatch_deletes_part(self):
        """A pinned file whose bytes fail SHA-256 is refused, the
        corrupt .part is deleted (never kept as resume state),
        and nothing is promoted."""
        dest = self._dest("kokoro-v1.0.onnx")
        resp = _FakeResp([b"wrong-bytes"], status=200, total=11)
        with mock.patch.object(proxy_mod, "_open_response",
                               return_value=resp):
            err = self._dl("https://example.invalid/kokoro-v1.0.onnx",
                           dest, label="voice engine (Kokoro)")
        self.assertIsNotNone(err)
        self.assertIn("arrived damaged", err)
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_suffix(".onnx.part").exists())

    def test_preflight_refusal_names_need_and_have(self):
        """A nearly-full disk refuses BEFORE any byte is written:
        the error names need vs free, and no .part exists."""
        rp_mod.disk_free_bytes = lambda path: 1000
        dest = self._dest()
        resp = _FakeResp([b"x" * 100], status=200,
                         total=10_000_000)
        with mock.patch.object(proxy_mod, "_open_response",
                               return_value=resp):
            err = self._dl("https://example.invalid/fixture.bin", dest)
        self.assertIsNotNone(err)
        self.assertIn("need", err)
        self.assertIn("only", err)
        self.assertIn("10 MB", err)
        self.assertFalse(dest.exists())
        self.assertFalse(dest.with_suffix(".bin.part").exists())

    def test_preflight_known_size_refuses_before_socket(self):
        """A brain tier's size is known up front, so its preflight
        refuses before any socket opens at all."""
        rp_mod.disk_free_bytes = lambda path: 1000
        dest = self._dest("Qwen3-4B-Instruct-2507-Q4_K_M.gguf")
        with mock.patch.object(proxy_mod, "_open_response",
                               side_effect=_never_open):
            err = self._dl(
                "https://example.invalid/Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
                dest, label="brain model (Qwen3-4B)")
        self.assertIsNotNone(err)
        self.assertIn("need", err)
        self.assertIn("2.5 GB", err)
        self.assertFalse(dest.exists())

    def test_metered_refusal_opens_no_socket(self):
        """A positively metered connection refuses at the entry
        point with 'paused' and no socket opens."""
        power_policy_mod.current_policy = (
            lambda: _metered_policy(True))
        dest = self._dest()
        with mock.patch.object(proxy_mod, "_open_response",
                               side_effect=_never_open):
            err = self._dl("http://127.0.0.1:9/fixture.bin", dest)
        self.assertIsNotNone(err)
        self.assertIn("paused", err)
        self.assertFalse(dest.exists())

    def test_clean_download_still_passes(self):
        """Control: unmetered + roomy disk + a serving host lands
        the file — the new gates did not break the happy path."""
        dest = self._dest()
        resp = _FakeResp([b"hello"], status=200, total=5)
        with mock.patch.object(proxy_mod, "_open_response",
                               return_value=resp):
            err = self._dl("https://example.invalid/fixture.bin", dest)
        self.assertIsNone(err, f"clean download failed: {err}")
        self.assertEqual(dest.read_bytes(), b"hello")


# ---------------------------------------------------------------------
# Whisper gates: metered + preflight before construction
# ---------------------------------------------------------------------

class WhisperGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._hub = Path(self._tmp.name) / "hub"
        self._hub.mkdir(parents=True)
        self._orig_policy = power_policy_mod.current_policy
        self.addCleanup(setattr, power_policy_mod, "current_policy",
                        self._orig_policy)
        power_policy_mod.current_policy = (
            lambda: _metered_policy(False))
        self._orig_free = rp_mod.disk_free_bytes
        self.addCleanup(setattr, rp_mod, "disk_free_bytes",
                        self._orig_free)
        rp_mod.disk_free_bytes = lambda path: 10 ** 12
        self._orig_hub = whisper_mod._whisper_hub_dir
        self.addCleanup(setattr, whisper_mod, "_whisper_hub_dir",
                        self._orig_hub)
        whisper_mod._whisper_hub_dir = lambda: self._hub
        self._orig_model = whisper_mod.effective_whisper_model_name
        self.addCleanup(setattr, whisper_mod,
                        "effective_whisper_model_name", self._orig_model)
        whisper_mod.effective_whisper_model_name = lambda: "small"
        self.calls = []
        _calls = self.calls

        class _FakeWhisperModel:
            def __init__(self, *args, **kwargs):
                _calls.append((args, kwargs))

        _fake_fw = _types_mod.ModuleType("faster_whisper")
        _fake_fw.WhisperModel = _FakeWhisperModel
        self._had_fw = "faster_whisper" in sys.modules
        self._old_fw = sys.modules.get("faster_whisper")
        sys.modules["faster_whisper"] = _fake_fw
        self.lines = []

    def tearDown(self):
        if self._had_fw:
            sys.modules["faster_whisper"] = self._old_fw
        else:
            sys.modules.pop("faster_whisper", None)

    def _fetch(self):
        whisper_mod._fetch_whisper_weights(self.lines.append)

    def test_metered_refuses_before_construction(self):
        """L-14: on a metered connection the ears fetch never
        constructs a WhisperModel — the note says paused, and
        typing is offered meanwhile."""
        power_policy_mod.current_policy = (
            lambda: _metered_policy(True))
        self._fetch()
        self.assertEqual(self.calls, [])
        self.assertTrue(any("metered" in line.lower()
                            for line in self.lines),
                        f"no metered note in {self.lines}")
        self.assertTrue(any("typing works" in line
                            for line in self.lines))

    def test_preflight_refuses_before_construction(self):
        """B2: a nearly-full disk refuses the ~484 MB ears fetch
        with need vs free, before faster-whisper downloads."""
        rp_mod.disk_free_bytes = lambda path: 1000
        self._fetch()
        self.assertEqual(self.calls, [])
        joined = " ".join(self.lines)
        self.assertIn("need", joined)
        self.assertIn("free", joined)
        self.assertIn("484 MB", joined)

    def test_preflight_pass_lets_construction_run(self):
        """Control: unmetered + roomy disk reaches the model
        construction."""
        self._fetch()
        self.assertEqual(len(self.calls), 1)

    def test_turbo_skips_preflight_without_a_number(self):
        """The turbo size is unmeasured, so no preflight refusal
        is invented for it — construction runs even on a nearly
        full disk (the honest skip, documented in the module)."""
        whisper_mod.effective_whisper_model_name = (
            lambda: "large-v3-turbo")
        rp_mod.disk_free_bytes = lambda path: 1000
        self._fetch()
        self.assertEqual(len(self.calls), 1)


# ---------------------------------------------------------------------
# Shared wording helpers
# ---------------------------------------------------------------------

class RefusalWordingTests(unittest.TestCase):
    def test_preflight_refusal_text_names_need_and_have(self):
        text = rp_mod.preflight_refusal_text(
            "D:\\data", 2_500_000_000, 1_000_000_000)
        self.assertIn("2.5 GB", text)
        self.assertIn("1.0 GB", text)
        self.assertIn("D:\\data", text)

    def test_metered_honesty_line_metered(self):
        line = power_policy_mod.metered_honesty_line(
            _metered_policy(True))
        self.assertIn("metered", line.lower())
        self.assertIn("paused", line.lower())

    def test_metered_honesty_line_unknown_says_so(self):
        """Unknown metered state must not read as protection:
        the line says the detector cannot tell."""
        line = power_policy_mod.metered_honesty_line(
            _metered_policy(None))
        self.assertIn("unknown", line.lower())
        self.assertIn("cannot tell", line.lower())
        self.assertIn("not claimed", line.lower())

    def test_metered_honesty_line_unmetered(self):
        line = power_policy_mod.metered_honesty_line(
            _metered_policy(False))
        self.assertIn("nmetered", line.lower())


# ---------------------------------------------------------------------
# Home download card (Phase 3 rows)
# ---------------------------------------------------------------------

_QT = False
_APP = None
HomeHudMixin = None
_VA_SNAPSHOT = None


def _qt_setup():
    """Module-import-time Qt probe (the @skipUnless below is
    evaluated at class definition, i.e. before any setUpModule
    runs, so the probe must happen here): the voice_assistant.*
    alias, a QApplication, then the GUI import. Without Qt (or
    on a GUI import failure) the card tests skip."""
    global _QT, _APP, HomeHudMixin, _VA_SNAPSHOT
    try:
        from PySide6.QtWidgets import QApplication as _QA
    except Exception:  # noqa: BLE001 — no Qt, card tests skip
        _QT = False
        return
    _VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                    if k == "voice_assistant"
                    or k.startswith("voice_assistant.")}
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    try:
        from gui.window_home_hud import (  # noqa: E402
            HomeHudMixin as _HHM)
        HomeHudMixin = _HHM
        _QT = True
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        _QT = False


_qt_setup()


def tearDownModule():
    global _VA_SNAPSHOT
    if _VA_SNAPSHOT is None:
        return
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        del sys.modules[key]
    sys.modules.update(_VA_SNAPSHOT)
    _VA_SNAPSHOT = None


class _FakeLabel:
    def __init__(self):
        self.text = ""

    def setText(self, text):
        self.text = text


class _FakeBar:
    def __init__(self):
        self.range = None
        self.value = None

    def setRange(self, lo, hi):
        self.range = (lo, hi)

    def setValue(self, value):
        self.value = value


class _FakeCard:
    def __init__(self):
        self.visible = None

    def setVisible(self, value):
        self.visible = value


class _FakeButton:
    def __init__(self):
        self.enabled = None

    def setEnabled(self, value):
        self.enabled = value


class _FakeTimer:
    def __init__(self):
        self.started = False

    def isActive(self):
        return False

    def start(self):
        self.started = True

    def stop(self):
        self.started = False


class _FakeFacade:
    """voice_assistant.core.gui_facade stand-in for the card."""

    def __init__(self, progress, model="small"):
        self._progress = progress
        self._model = model
        self.cancel_calls = 0
        self.local_assets = self._LocalAssets(self)
        self.downloads = self._Downloads(self)
        self.power_policy = power_policy_mod

    def format_bytes(self, n):
        if n >= 1_000_000_000:
            return "%.1f GB" % (n / 1_000_000_000)
        if n >= 1_000_000:
            return "%.0f MB" % (n / 1_000_000)
        return "%d B" % n

    class _LocalAssets:
        def __init__(self, outer):
            self._outer = outer

        def pack_progress(self):
            return self._outer._progress

        def effective_whisper_model_name(self):
            return self._outer._model

    class _Downloads:
        def __init__(self, outer):
            self._outer = outer

        def is_running(self):
            return False

        def cancel(self):
            self._outer.cancel_calls += 1


def _stage_progress(*, state="downloading", current="brain",
                    stages, last_error=None):
    return {
        "stages": stages,
        "current_stage": current,
        "overall_pct": None,
        "overall_done_bytes": 0,
        "overall_total_bytes": None,
        "ready": {"ears": False, "voice": False, "brain": False},
        "complete": False,
        "state": state,
        "last_error": last_error,
        "last_failed_at": None,
        "last_served_by": None,
    }


def _stage(name, state="waiting", done=0, total=None, pct=None,
           error=None, ready=False):
    return {"stage": name, "state": state, "done_bytes": done,
            "total_bytes": total, "pct": pct, "ready": ready,
            "error": error, "via": None}


@unittest.skipUnless(_QT, "Qt / Home HUD import unavailable")
class HomeDownloadCardTests(unittest.TestCase):
    def setUp(self):
        self._facade_mod = None
        self._old_facade = sys.modules.get(
            "voice_assistant.core.gui_facade")

    def tearDown(self):
        if self._old_facade is None:
            sys.modules.pop("voice_assistant.core.gui_facade", None)
        else:
            sys.modules["voice_assistant.core.gui_facade"] = (
                self._old_facade)

    def _fake_self(self, progress, model="small"):
        facade = _FakeFacade(progress, model=model)
        mod = _types_mod.ModuleType(
            "voice_assistant.core.gui_facade")
        mod.local_assets = facade.local_assets
        mod.downloads = facade.downloads
        mod.power_policy = facade.power_policy
        mod.format_bytes = facade.format_bytes
        sys.modules["voice_assistant.core.gui_facade"] = mod
        self._facade = facade
        obj = object.__new__(HomeHudMixin)
        obj.home_download_card = _FakeCard()
        obj._home_dl_stage_label = _FakeLabel()
        obj._home_dl_detail_label = _FakeLabel()
        obj._home_dl_bar = _FakeBar()
        obj._home_dl_cancel_btn = _FakeButton()
        obj._home_dl_retry_btn = _FakeButton()
        obj._home_dl_prev = None
        obj._home_dl_timer = _FakeTimer()
        obj.width = lambda: 1200
        obj._brain_engine = lambda: "local"
        obj._local_pack_wanted = lambda: True
        return obj

    def test_failed_card_shows_real_error_not_generic(self):
        """A preflight refusal reaches the card's stage line with
        its need-vs-free numbers — never the generic line."""
        refusal = ("Not enough free space to download: need 2.5 GB "
                   "free, only 1.0 GB free on D:\\data — free up "
                   "some space and try again")
        progress = _stage_progress(
            state="failed", current="brain",
            stages=[_stage("ears", state="done", done=483_546_902,
                           total=483_546_902, pct=100.0, ready=True),
                    _stage("voice", state="done", done=337_000_000,
                           total=337_000_000, pct=100.0, ready=True),
                    _stage("brain", state="error", done=0,
                           total=2_500_000_000, error=refusal)],
            last_error=refusal)
        obj = self._fake_self(progress)
        HomeHudMixin._refresh_home_download_card(obj)
        self.assertIn("2.5 GB", obj._home_dl_stage_label.text)
        self.assertIn("1.0 GB", obj._home_dl_stage_label.text)
        self.assertNotIn("check your connection",
                         obj._home_dl_stage_label.text)
        self.assertTrue(obj.home_download_card.visible)

    def test_ears_row_claims_484mb_only_for_small(self):
        """The ears row shows 'about 484 MB' for the measured
        small model — and no total at all for turbo."""
        base_stages = [
            _stage("ears", state="downloading",
                   done=100_000_000),
            _stage("voice"), _stage("brain")]
        progress = _stage_progress(
            state="downloading", current="ears", stages=base_stages)
        obj = self._fake_self(progress, model="small")
        HomeHudMixin._refresh_home_download_card(obj)
        self.assertIn("about 484 MB",
                      obj._home_dl_stage_label.text)
        progress2 = _stage_progress(
            state="downloading", current="ears",
            stages=[_stage("ears", state="downloading",
                           done=100_000_000),
                    _stage("voice"), _stage("brain")])
        obj2 = self._fake_self(progress2, model="large-v3-turbo")
        HomeHudMixin._refresh_home_download_card(obj2)
        self.assertNotIn("484 MB",
                         obj2._home_dl_stage_label.text)
        self.assertIn("total size not reported",
                      obj2._home_dl_stage_label.text)
        # Indeterminate, never a fake percentage.
        self.assertEqual(obj2._home_dl_bar.range, (0, 0))

    def test_metered_failure_shows_honesty_line(self):
        """A metered refusal on the card carries the honesty line
        about the detector, not just the pause."""
        refusal = ("downloads paused by power/network policy "
                   "(metered connection — downloads paused)")
        progress = _stage_progress(
            state="failed", current="brain",
            stages=[_stage("ears"), _stage("voice"),
                    _stage("brain", state="error", error=refusal)],
            last_error=refusal)
        obj = self._fake_self(progress)
        HomeHudMixin._refresh_home_download_card(obj)
        self.assertIn("metered",
                      obj._home_dl_detail_label.text.lower())
        self.assertIn("cannot tell",
                      obj._home_dl_detail_label.text.lower())

    def test_eta_format(self):
        self.assertEqual(
            HomeHudMixin._home_dl_format_eta(45), "about 45 s left")
        self.assertEqual(
            HomeHudMixin._home_dl_format_eta(150),
            "about 2 min 30 s left")

    def test_whisper_note_helper(self):
        self.assertEqual(
            HomeHudMixin._home_dl_whisper_note("small"),
            "about 484 MB in total")
        self.assertEqual(
            HomeHudMixin._home_dl_whisper_note("large-v3-turbo"), "")
        self.assertEqual(
            HomeHudMixin._home_dl_whisper_note(None), "")

    def test_cancel_calls_download_manager(self):
        """Cancel on the card reaches downloads.cancel()."""
        progress = _stage_progress(
            state="downloading", current="brain",
            stages=[_stage("ears", state="done", ready=True),
                    _stage("voice", state="done", ready=True),
                    _stage("brain", state="downloading",
                           done=1000, total=2_500_000_000)])
        obj = self._fake_self(progress)
        obj._setup_local_brain = lambda: None
        HomeHudMixin._on_home_download_cancel(obj)
        self.assertEqual(self._facade.cancel_calls, 1)
        # The handler's "Cancelling" line is repainted by the
        # refresh that follows it (Phase 2 behaviour) — the seam
        # call above is the assertion that matters.

    def test_retry_calls_setup_local_brain(self):
        """Retry on the card re-runs the setup seam (resumes from
        .part files) instead of starting over."""
        progress = _stage_progress(
            state="failed", current="brain",
            stages=[_stage("ears", state="done", ready=True),
                    _stage("voice", state="done", ready=True),
                    _stage("brain", state="error",
                           error="download of brain failed: boom")])
        obj = self._fake_self(progress)
        called = []
        obj._setup_local_brain = lambda: called.append(True)
        HomeHudMixin._on_home_download_retry(obj)
        self.assertEqual(called, [True])


if __name__ == "__main__":
    unittest.main()
