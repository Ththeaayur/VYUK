import math
import os
import pathlib
import sys
import tempfile
import types
import unittest
import zipfile
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))
try:
    import sounddevice  # noqa: F401
except Exception:
    sys.modules.setdefault("sounddevice", types.ModuleType("sounddevice"))

try:
    from PySide6.QtWidgets import QApplication, QLabel
    _QT = True
except Exception:
    _QT = False

_APP = None


def setUpModule():
    global _APP
    if not _QT:
        return
    if QApplication.instance() is None:
        _APP = QApplication(sys.argv)
    pkg = types.ModuleType("voice_assistant")
    pkg.__path__ = [str(ROOT)]
    core = types.ModuleType("voice_assistant.core")
    core.__path__ = [str(ROOT / "core")]
    sys.modules.setdefault("voice_assistant", pkg)
    sys.modules.setdefault("voice_assistant.core", core)


class RamValidationTests(unittest.TestCase):
    def test_broken_ram_never_sizes_quality(self):
        from core.voice import local_assets_model as m

        for bad in (None, 0, -1, math.nan, math.inf, -math.inf,
                    True, "8", object()):
            self.assertEqual("balanced", m.auto_tier_for_ram(bad),
                             repr(bad))
        self.assertEqual("lite", m.auto_tier_for_ram(4))
        self.assertEqual("lite", m.auto_tier_for_ram(10))
        self.assertEqual("balanced", m.auto_tier_for_ram(16))
        self.assertEqual("quality", m.auto_tier_for_ram(32))

    def test_total_ram_gb_broken_psutil_reads_unknown(self):
        from core.voice import local_assets_model as m

        fake = types.ModuleType("psutil")
        for total in (0, -8_000_000_000, math.nan, math.inf, True,
                      "8GB", None):
            fake.virtual_memory = (
                lambda t=total: types.SimpleNamespace(total=t))
            with mock.patch.dict(sys.modules, {"psutil": fake}):
                self.assertIsNone(m.total_ram_gb(), repr(total))
        fake.virtual_memory = lambda: types.SimpleNamespace(
            total=8_000_000_000)
        with mock.patch.dict(sys.modules, {"psutil": fake}):
            self.assertEqual(8.0, m.total_ram_gb())

    def test_continuity_tier_rejects_broken_ram(self):
        from core.continuity import tier_for_ram

        for bad in (math.nan, math.inf, True, "8192"):
            self.assertFalse(tier_for_ram(bad)["ok"], repr(bad))
        self.assertEqual("core-only", tier_for_ram(2048)["tier"])
        self.assertEqual("full", tier_for_ram(32768)["tier"])


class MachineProfileTests(unittest.TestCase):
    def test_sentence_survives_corrupt_profile(self):
        from core.voice import local_assets_model as m

        cases = [
            {"ram_gb": math.nan, "cpu_cores": 4, "gpu": "",
             "local_tier": "lite"},
            {"ram_gb": math.inf, "cpu_cores": 4, "gpu": "",
             "local_tier": "lite"},
            {"ram_gb": True, "cpu_cores": True, "gpu": 123,
             "local_tier": None},
            {"ram_gb": -4, "cpu_cores": 0, "gpu": "",
             "local_tier": "quality"},
            {"ram_gb": 8, "cpu_cores": -2, "gpu": "",
             "local_tier": "bogus"},
        ]
        for prof in cases:
            text = m.machine_profile_sentence(prof)
            self.assertNotIn("nan", text.lower(), prof)
            self.assertNotIn("True", text, prof)
            self.assertNotIn("-4 GB", text, prof)
            self.assertNotIn("Bogus", text, prof)
        good = m.machine_profile_sentence(
            {"ram_gb": 8.0, "cpu_cores": 1, "gpu": "",
             "local_tier": "lite"})
        self.assertIn("8 GB RAM, 1 core", good)
        self.assertIn("Lite brain", good)

    def test_corrupt_stored_profile_needs_refresh(self):
        from core.voice import local_assets_model as m

        for prof in ({"ram_gb": math.nan, "cpu_cores": 4},
                     {"ram_gb": True, "cpu_cores": 4},
                     {"ram_gb": 8.0, "cpu_cores": "4"},
                     {"ram_gb": 8.0, "cpu_cores": 0}):
            self.assertTrue(
                m.machine_profile_needs_refresh(prof), prof)

    def test_cpu_probe_broken_budget_never_hangs(self):
        from core.voice import local_assets_model as m

        for budget in (math.nan, math.inf, -1, "2", True, None):
            probe = m._cpu_probe(budget)
            self.assertGreaterEqual(probe["iters"], 0, repr(budget))
            self.assertLessEqual(probe["seconds"], 6.0, repr(budget))

    def test_measure_records_zero_free_disk_honestly(self):
        from core.voice import local_assets_model as m

        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(
                    m, "total_ram_gb", return_value=4.0), \
                    mock.patch("shutil.disk_usage",
                               return_value=types.SimpleNamespace(
                                   free=0)):
                profile = m.measure_machine_profile(
                    cpu_budget_s=0, data_dir=td)
            self.assertEqual(0.0, profile["disk_free_gb"])
            self.assertEqual("lite", profile["local_tier"])


class DiskPreflightTests(unittest.TestCase):
    def test_broken_figures_are_error_verdicts_not_raises(self):
        from core.resilience import resilience_power as rp

        for req in (math.nan, math.inf, -5, True, "100", None):
            verdict = rp.preflight_free_space("/tmp", req)
            self.assertFalse(verdict["ok"], repr(req))
            self.assertIn("error", verdict, repr(req))
        for free in (math.nan, -100, True, "lots", None):
            with mock.patch.object(rp, "disk_free_bytes",
                                   return_value=free):
                verdict = rp.preflight_free_space("/tmp", 1000)
            self.assertFalse(verdict["ok"], repr(free))
            self.assertIn("error", verdict, repr(free))
        with mock.patch.object(rp, "disk_free_bytes",
                               return_value=500):
            verdict = rp.preflight_free_space("/tmp", 1000)
        self.assertEqual({"ok": False, "free": 500,
                          "required": 1000}, verdict)

    def test_refusal_text_survives_broken_figures(self):
        from core.resilience import resilience_power as rp

        text = rp.preflight_refusal_text("/tmp", math.inf, math.nan)
        self.assertIn("free up some space", text)

    def test_reserve_before_write_refuses_broken_sizes(self):
        from core.resilience import resilience_power as rp

        for data_len in (math.nan, math.inf, -1, True, "10"):
            with self.assertRaises(rp.DiskFullError):
                rp.reserve_before_write("/tmp", data_len)
        with mock.patch.object(rp, "disk_free_bytes",
                               return_value=math.nan):
            with self.assertRaises(rp.DiskFullError):
                rp.reserve_before_write("/tmp", 10)

    def test_known_sizes_cover_vision_downloads(self):
        from core.voice import local_assets_proxy as proxy
        from core.voice import local_assets_vlm as vlm

        self.assertEqual(
            vlm.QWEN3_VL_MODEL_BYTES,
            proxy._known_download_bytes(
                pathlib.Path(vlm.QWEN3_VL_MODEL_FILE)))
        self.assertEqual(
            vlm.QWEN3_VL_MMPROJ_BYTES,
            proxy._known_download_bytes(
                pathlib.Path(vlm.QWEN3_VL_MMPROJ_FILE)))
        granite = vlm.GRANITE_FILES[1]
        self.assertEqual(
            granite[1],
            proxy._known_download_bytes(
                pathlib.Path(pathlib.Path(granite[0]).name)))
        self.assertIsNone(proxy._known_download_bytes(
            pathlib.Path("kokoro-v1.0.onnx")))

    def test_brain_consent_not_offered_when_disk_cannot_hold_it(self):
        from core.voice import local_assets_ensure as ensure_mod

        calls = []
        with mock.patch.object(
                ensure_mod, "brain_consent_status",
                return_value="needed"), \
                mock.patch.object(
                    ensure_mod, "_brain_disk_refusal",
                    return_value="Not enough free space to "
                                 "download: need 2.5 GB free, "
                                 "only 100 MB free"), \
                mock.patch.object(
                    ensure_mod, "_fetch_whisper_weights",
                    lambda emit: None), \
                mock.patch.object(ensure_mod, "kokoro_ready",
                                  return_value=True), \
                mock.patch.object(
                    ensure_mod, "_fetch_wake_model",
                    lambda emit, ce: None), \
                mock.patch.object(
                    ensure_mod, "_fetch_piper_voice",
                    lambda emit, ce: None), \
                mock.patch.object(ensure_mod, "model_ready",
                                  return_value=False), \
                mock.patch.object(
                    ensure_mod, "_fetch_vlm_model",
                    lambda emit, ce: None), \
                mock.patch.object(
                    ensure_mod, "download_file",
                    side_effect=lambda *a, **k: calls.append(a)):
            lines = ensure_mod._ensure_local_assets_serialized(
                lambda line: None, None)
        self.assertEqual([], calls)
        self.assertFalse(any("NEEDS-BRAIN-CONSENT" in line
                             for line in lines), lines)
        self.assertTrue(any("not offered" in line
                            and "free space" in line
                            for line in lines), lines)
        self.assertFalse(any(line.startswith("ERROR:")
                             for line in lines), lines)

    def test_wake_unpack_refuses_before_extracting_on_low_disk(self):
        from core.voice import local_assets_piperwake as pw

        with tempfile.TemporaryDirectory() as td:
            zip_path = pathlib.Path(td) / "wake.zip"
            with zipfile.ZipFile(zip_path, "w") as zf:
                zf.writestr("model/file.bin", b"x" * 100000)
            wake_dir = pathlib.Path(td) / "vosk"
            from core.resilience import resilience_power as rp
            with mock.patch.object(pw, "WAKE_DIR", wake_dir), \
                    mock.patch.object(rp, "disk_free_bytes",
                                      return_value=10):
                error = pw._extract_wake_model(zip_path)
            self.assertIsNotNone(error)
            self.assertIn("free space", error)
            self.assertFalse(
                (wake_dir / "model" / "file.bin").exists())


class NoAudioHardwareTests(unittest.TestCase):
    def test_get_devices_no_audio_subsystem_reads_empty(self):
        from core.voice import audio_devices_mic as adm

        fake = types.SimpleNamespace(
            query_devices=mock.Mock(
                side_effect=RuntimeError("no PortAudio")),
            query_hostapis=mock.Mock(side_effect=RuntimeError("x")))
        with mock.patch.object(adm, "sd", fake):
            self.assertEqual({"inputs": [], "outputs": []},
                             adm.AudioDevicesMicMixin.get_devices())

    def test_get_devices_skips_malformed_entries(self):
        from core.voice import audio_devices_mic as adm

        devices = [
            {"name": "Mic", "max_input_channels": 1,
             "max_output_channels": 0},
            {"max_input_channels": 1, "max_output_channels": 2},
            {"name": "Broken", "max_input_channels": "many",
             "max_output_channels": math.inf},
            {"name": "Speakers", "max_input_channels": 0,
             "max_output_channels": 2},
            "not a device",
        ]
        fake = types.SimpleNamespace(
            query_devices=lambda: devices,
            query_hostapis=lambda: [])
        with mock.patch.object(adm, "sd", fake):
            devs = adm.AudioDevicesMicMixin.get_devices()
        self.assertEqual(["Mic"],
                         [d["name"] for d in devs["inputs"]])
        self.assertEqual(["Speakers"],
                         [d["name"] for d in devs["outputs"]])

    @unittest.skipUnless(_QT, "PySide6 absent")
    def test_speaker_failure_shows_hint_with_next_step(self):
        from gui.window_session_connection import (
            SessionConnectionMixin, _SPEAKER_HINT)
        import gui.window_session_connection as wsc

        host = SessionConnectionMixin.__new__(SessionConnectionMixin)
        host.worker = types.SimpleNamespace(is_alive=lambda: True)
        host._mic_watch_timer = types.SimpleNamespace(
            stop=lambda: None)
        host._deaf_since = None
        host._deaf_hint_active = False
        host._deaf_hint_text = ""
        host._deaf_saved_caption = None
        host._mic_status_failures = 0
        host._mic_stall_noted = False
        host.caption_label = QLabel("Listening")
        status = {"state": "ok", "device": "Mic", "muted": False,
                  "open_error": None,
                  "output_error": "PortAudioError: no output",
                  "mic_starved_seconds": 0.0,
                  "callback_stalled": False}
        fake_audio = types.SimpleNamespace(
            mic_status=lambda: status,
            _mic_consumer_active=True)
        with mock.patch.object(wsc, "audio_manager", fake_audio), \
                mock.patch.object(
                    wsc, "live_session",
                    types.SimpleNamespace(is_connected=True)):
            host._mic_watch_tick()
        self.assertEqual(_SPEAKER_HINT, host.caption_label.text())
        self.assertIn("text", _SPEAKER_HINT)
        status["output_error"] = None
        with mock.patch.object(wsc, "audio_manager", fake_audio), \
                mock.patch.object(
                    wsc, "live_session",
                    types.SimpleNamespace(is_connected=True)):
            host._mic_watch_tick()
        self.assertEqual("Listening", host.caption_label.text())


class GpuAbsentTests(unittest.TestCase):
    def test_whisper_broken_gpu_falls_back_to_cpu(self):
        from core.voice import asr

        calls = []

        def fake_model(arg, device=None, compute_type=None):
            calls.append(device)
            if device == "auto":
                raise RuntimeError(
                    "CUDA failed with error no CUDA-capable device")
            return "cpu-model"

        fake_pkg = types.ModuleType("faster_whisper")
        fake_pkg.WhisperModel = fake_model
        with mock.patch.dict(sys.modules,
                             {"faster_whisper": fake_pkg}):
            self.assertEqual(
                "cpu-model", asr._construct_whisper_model("small"))
        self.assertEqual(["auto", "cpu"], calls)

    def test_whisper_network_failure_never_retries(self):
        from core.voice import asr

        calls = []

        def fake_model(arg, device=None, compute_type=None):
            calls.append(device)
            raise RuntimeError("connection reset by peer")

        fake_pkg = types.ModuleType("faster_whisper")
        fake_pkg.WhisperModel = fake_model
        with mock.patch.dict(sys.modules,
                             {"faster_whisper": fake_pkg}):
            with self.assertRaises(RuntimeError):
                asr._construct_whisper_model("small")
        self.assertEqual(["auto"], calls)

    def test_camera_constructor_failure_reads_no_frame(self):
        from core.desktop import vision_manager as vm

        manager = vm.VisionManager.__new__(vm.VisionManager)
        manager.camera_index = 0
        fake_cv2 = types.SimpleNamespace(
            VideoCapture=mock.Mock(
                side_effect=RuntimeError("no backend")))
        with mock.patch.object(vm, "HAS_OPENCV", True), \
                mock.patch.object(vm, "cv2", fake_cv2, create=True), \
                mock.patch.object(
                    vm, "_capture_block_reason",
                    return_value=None), \
                mock.patch(
                    "core.capture_guard.ensure_capture_allowed",
                    return_value=(True, "")):
            self.assertIsNone(manager.capture_webcam())

    def test_camera_unopened_is_released(self):
        from core.desktop import vision_manager as vm

        manager = vm.VisionManager.__new__(vm.VisionManager)
        manager.camera_index = 0
        cap = types.SimpleNamespace(
            isOpened=lambda: False,
            release=mock.Mock())
        fake_cv2 = types.SimpleNamespace(
            VideoCapture=lambda index: cap)
        with mock.patch.object(vm, "HAS_OPENCV", True), \
                mock.patch.object(vm, "cv2", fake_cv2, create=True), \
                mock.patch.object(
                    vm, "_capture_block_reason",
                    return_value=None), \
                mock.patch(
                    "core.capture_guard.ensure_capture_allowed",
                    return_value=(True, "")):
            self.assertIsNone(manager.capture_webcam())
        cap.release.assert_called_once()


if __name__ == "__main__":
    unittest.main()
