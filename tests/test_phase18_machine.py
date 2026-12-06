"""Phase 18 §6c — the machine profile (D-PC-1..4).

measure_machine_profile() measures this PC once (RAM, CPU cores +
bounded probe, GPU best-effort, disk free) and stores it as
data/machine_profile.json; machine_profile_sentence() renders it
in plain words for Settings. The profile is measured state, not a
user setting — a JSON file in data/, not a config field.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.voice import local_assets_model as _m  # noqa: E402


class MeasureTests(unittest.TestCase):
    """The measurement itself: complete, bounded, honest."""

    def test_measure_returns_every_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = _m.measure_machine_profile(
                cpu_budget_s=0.1, data_dir=tmp)
            for key in ("ram_gb", "cpu_cores", "cpu_probe_iters",
                        "cpu_probe_seconds", "gpu", "disk_free_gb",
                        "local_tier", "whisper_tier",
                        "whisper_source", "measured_at"):
                self.assertIn(key, profile, key)
            self.assertEqual(profile["local_tier"],
                             _m.auto_tier_for_ram(profile["ram_gb"]))

    def test_measure_is_under_five_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            start = time.perf_counter()
            _m.measure_machine_profile(data_dir=tmp)
            self.assertLess(time.perf_counter() - start, 5.0)

    def test_cpu_probe_is_bounded_by_its_budget(self):
        probe = _m._cpu_probe(0.2)
        self.assertGreater(probe["iters"], 0)
        self.assertLessEqual(probe["seconds"], 0.6)

    def test_measure_never_raises_when_everything_is_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(_m, "total_ram_gb",
                                   return_value=None), \
                    mock.patch.object(_m, "_gpu_name",
                                      return_value=""), \
                    mock.patch("shutil.disk_usage",
                               side_effect=OSError("no disk")):
                profile = _m.measure_machine_profile(
                    cpu_budget_s=0.05, data_dir=tmp)
            self.assertIsNone(profile["ram_gb"])
            self.assertEqual(profile["gpu"], "")
            self.assertIsNone(profile["disk_free_gb"])
            self.assertEqual(profile["local_tier"], "balanced")

    def test_round_trip_and_corrupt_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            profile = _m.measure_machine_profile(
                cpu_budget_s=0.05, data_dir=tmp)
            self.assertEqual(_m.read_machine_profile(data_dir=tmp),
                             profile)
            Path(tmp, "machine_profile.json").write_text(
                "{not json", encoding="utf-8")
            self.assertIsNone(_m.read_machine_profile(data_dir=tmp))
            Path(tmp, "machine_profile.json").write_text(
                "[1, 2]", encoding="utf-8")
            self.assertIsNone(_m.read_machine_profile(data_dir=tmp))


class SentenceTests(unittest.TestCase):
    """The plain-words line for Settings."""

    def _profile(self, **over):
        base = {"ram_gb": 8.0, "cpu_cores": 4,
                "cpu_probe_iters": 1000, "cpu_probe_seconds": 0.5,
                "gpu": "", "disk_free_gb": 100.0,
                "local_tier": "lite", "whisper_tier": "small",
                "whisper_source": "auto",
                "measured_at": "2026-12-05T10:00:00+00:00"}
        base.update(over)
        return base

    def test_full_sentence(self):
        self.assertEqual(
            _m.machine_profile_sentence(self._profile()),
            "8 GB RAM, 4 cores, no dedicated graphics — "
            "running the Lite brain.")

    def test_gpu_named(self):
        self.assertEqual(
            _m.machine_profile_sentence(self._profile(
                gpu="NVIDIA GeForce RTX 4060", local_tier="quality")),
            "8 GB RAM, 4 cores, dedicated graphics "
            "(NVIDIA GeForce RTX 4060) — running the Quality brain.")

    def test_unknown_values_read_as_unknown(self):
        self.assertEqual(
            _m.machine_profile_sentence(self._profile(
                ram_gb=None, cpu_cores=None)),
            "RAM unknown, cores unknown, no dedicated graphics — "
            "running the Lite brain.")

    def test_no_profile_says_so(self):
        self.assertIn("hasn't been measured yet",
                      _m.machine_profile_sentence(None))

    def test_single_core_reads_singular(self):
        self.assertIn("1 core,",
                      _m.machine_profile_sentence(
                          self._profile(cpu_cores=1)))


class RefreshTests(unittest.TestCase):
    """D-PC-2: re-measure when the machine changes."""

    def test_no_profile_needs_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(
                _m.machine_profile_needs_refresh(data_dir=tmp))

    def test_matching_profile_is_fresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(_m, "total_ram_gb",
                                   return_value=8.0):
                _m.measure_machine_profile(
                    cpu_budget_s=0.05, data_dir=tmp)
                self.assertFalse(
                    _m.machine_profile_needs_refresh(data_dir=tmp))

    def test_ram_change_over_one_gb_needs_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(_m, "total_ram_gb",
                                   return_value=8.0):
                _m.measure_machine_profile(
                    cpu_budget_s=0.05, data_dir=tmp)
            with mock.patch.object(_m, "total_ram_gb",
                                   return_value=16.0):
                self.assertTrue(
                    _m.machine_profile_needs_refresh(data_dir=tmp))

    def test_small_ram_drift_does_not_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(_m, "total_ram_gb",
                                   return_value=8.0):
                _m.measure_machine_profile(
                    cpu_budget_s=0.05, data_dir=tmp)
            with mock.patch.object(_m, "total_ram_gb",
                                   return_value=8.5):
                self.assertFalse(
                    _m.machine_profile_needs_refresh(data_dir=tmp))

    def test_core_change_needs_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(_m, "total_ram_gb",
                                   return_value=8.0):
                profile = _m.measure_machine_profile(
                    cpu_budget_s=0.05, data_dir=tmp)
            profile["cpu_cores"] = (profile["cpu_cores"] or 4) + 4
            _m.write_machine_profile(profile, data_dir=tmp)
            self.assertTrue(
                _m.machine_profile_needs_refresh(data_dir=tmp))


class GpuNameTests(unittest.TestCase):
    """_gpu_name parses gpu_info()'s public shapes, and any
    other shape reads as no GPU — never as a name."""

    def test_one_adapter(self):
        with mock.patch(
                "core.skills_system_bench.gpu_info",
                return_value="Graphics card: NVIDIA GeForce RTX "
                             "4060 — 8188 MB VRAM, driver 566.36."):
            self.assertEqual(
                _m._gpu_name(),
                "NVIDIA GeForce RTX 4060 — 8188 MB VRAM, "
                "driver 566.36")

    def test_several_adapters_takes_the_first(self):
        with mock.patch(
                "core.skills_system_bench.gpu_info",
                return_value="2 graphics adapters:\n"
                             "• NVIDIA GeForce RTX 4060\n"
                             "• Intel(R) UHD Graphics 770"):
            self.assertEqual(_m._gpu_name(),
                             "NVIDIA GeForce RTX 4060")

    def test_could_not_read_reads_as_no_gpu(self):
        with mock.patch(
                "core.skills_system_bench.gpu_info",
                return_value="I couldn't read the graphics card "
                             "on this system — none of the usual "
                             "sources had an answer."):
            self.assertEqual(_m._gpu_name(), "")


class CapabilityMatrixTests(unittest.TestCase):
    """Phase 18 §6 (installer plan §3): every signed-in ×
    online × models cell has a defined behaviour — no cell
    crashes, hangs, or shows a blank screen."""

    def test_all_nine_plan_rows_are_defined(self):
        from core.health import capability_probes as _cp

        rows = _cp.capability_matrix_rows()
        self.assertEqual(len(rows), 9)
        for signed_in, online, models, what in rows:
            self.assertTrue(what.strip())
            self.assertEqual(
                _cp.capability_for(signed_in, online, models),
                what)

    def test_every_domain_combination_has_a_behaviour(self):
        from core.health import capability_probes as _cp

        for signed_in in (True, False):
            for online in (True, False):
                for models in _cp.CAPABILITY_MODELS:
                    behaviour = _cp.capability_for(
                        signed_in, online, models)
                    self.assertTrue(behaviour.strip())
                    self.assertNotIn("crash", behaviour.lower())
                    self.assertNotIn("blank", behaviour.lower())

    def test_all_resolves_to_whisper_plus_gguf_offline(self):
        from core.health import capability_probes as _cp

        self.assertEqual(
            _cp.capability_for(True, False, "all"),
            _cp.capability_for(True, False, "whisper+gguf"))
        self.assertEqual(
            _cp.capability_for(False, True, "all"),
            _cp.capability_for(False, True, "whisper+gguf"))

    def test_unknown_models_reads_as_the_bottom_row(self):
        from core.health import capability_probes as _cp

        self.assertEqual(
            _cp.capability_for(True, True, "mystery"),
            _cp.CAPABILITY_FALLBACK)
        self.assertEqual(
            _cp.capability_for(False, False, "none"),
            _cp.CAPABILITY_FALLBACK)

    def test_bottom_row_names_the_offer(self):
        from core.health import capability_probes as _cp

        self.assertIn("offers retry", _cp.CAPABILITY_FALLBACK)


if __name__ == "__main__":
    unittest.main()


# The Doctor page display: the profile sentence shows in the
# hero card. Qt-only, via the test_doctorui _StubWindow shape.
try:
    from PySide6.QtWidgets import QApplication as _QA
    _QT = True
except Exception:  # noqa: BLE001 — headless / no Qt
    _QA = None
    _QT = False

if _QT and "voice_assistant" not in sys.modules:
    import types as _types_mod

    _ROOT = str(Path(__file__).resolve().parents[1])
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [_ROOT]
    _core = _types_mod.ModuleType("voice_assistant.core")
    _core.__path__ = [os.path.join(_ROOT, "core")]
    sys.modules["voice_assistant"] = _pkg
    sys.modules["voice_assistant.core"] = _core


@unittest.skipUnless(_QT, "Qt unavailable")
class DoctorProfileLineTests(unittest.TestCase):
    """Phase 18 §6c: Settings (Doctor hero) shows the profile
    in plain words — or says it hasn't been measured yet."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _page(self):
        from gui.doctor_page import DoctorPage

        class _StubWindow:
            def __init__(self):
                self.settings = None

            def _show_page(self, *args):
                pass

            def show_settings_card(self, *args):
                pass

            def _setup_local_brain(self):
                pass

        page = DoctorPage(_StubWindow())
        self.addCleanup(page.deleteLater)
        return page

    def test_hero_shows_the_profile_sentence(self):
        profile = _m.measure_machine_profile(
            cpu_budget_s=0.05)
        self.addCleanup(
            lambda: Path("data/machine_profile.json").unlink(
                missing_ok=True))
        page = self._page()
        self.assertEqual(page.hero_machine.text(),
                         _m.machine_profile_sentence(profile))

    def test_hero_says_not_measured_when_absent(self):
        target = Path("data/machine_profile.json")
        if target.exists():
            target.unlink()
        self.addCleanup(
            lambda: target.unlink(missing_ok=True))
        page = self._page()
        self.assertIn("hasn't been measured yet",
                      page.hero_machine.text())
