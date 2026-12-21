import hashlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

import doctor
from core import developer_telemetry_doctor as telemetry
from core.health import asset_repair, capability_probes
from core.voice import mic_doctor


def run_check(fn, *args, **kwargs):
    doctor._counts.update(PASS=0, WARN=0, FAIL=0)
    doctor._check_outcomes.clear()
    doctor._CURRENT_CHECK_NAME = fn.__name__
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*args, **kwargs)
    return dict(doctor._counts), buf.getvalue()


class MicDoctorShapeTests(unittest.TestCase):
    def test_nan_meter_is_not_ok(self):
        result = mic_doctor.diagnose(meter_peak=float("nan"))
        self.assertNotEqual(result["verdict"], "ok")

    def test_false_strings_and_bad_shapes(self):
        self.assertNotEqual(
            mic_doctor.diagnose(volume={"mute": "false", "level": 0.5})["verdict"],
            "os_muted")
        self.assertIsNone(mic_doctor.classify_stream_flags(
            {"silent_buffer": "false"}))
        self.assertIsNone(mic_doctor.classify_stream_flags("silent"))
        result = mic_doctor.diagnose(
            endpoint="active", volume={"level": "loud"}, meter_peak="high",
            stream_hearing="false", stream_note=123)
        self.assertEqual(result["verdict"], "unprobed")

    def test_flat_meter_does_not_claim_unprobed_settings_clean(self):
        result = mic_doctor.diagnose(meter_peak=0.0)
        self.assertIn("not fully probed", result["sentence"])
        result = mic_doctor.diagnose(
            endpoint={"state_name": " Active "},
            volume={"mute": False, "level": 0.5}, meter_peak=0.0)
        self.assertIn("settings are clean", result["sentence"])

    def test_endpoint_state_case_and_dead_band_hearing_shape(self):
        self.assertEqual(
            mic_doctor.diagnose(endpoint={"state_name": " Disabled "})["verdict"],
            "endpoint_disabled")
        self.assertEqual(
            mic_doctor.diagnose(meter_peak=0.01, stream_hearing="false")["verdict"],
            "inconclusive")

    def test_run_diagnosis_bad_meter_seconds_never_raises(self):
        result = mic_doctor.run_diagnosis(
            meter_seconds="3", os_state="unknown")
        self.assertIn("verdict", result)


class TelemetryDoctorTests(unittest.TestCase):
    def test_vscode_jsonc_off_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            path.write_text(
                '{\n// note\n"telemetry.telemetryLevel": "off",\n}',
                encoding="utf-8")
            self.assertEqual(telemetry.vscode_telemetry_level(str(path)), "off")
            path.write_text('{"telemetry.telemetryLevel": false}',
                            encoding="utf-8")
            self.assertIn("unrecognised",
                          telemetry.vscode_telemetry_level(str(path)))

    def test_gh_config_substring_does_not_force_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.yml"
            path.write_text("telemetry: enabled # not disabled\n",
                            encoding="utf-8")
            state = telemetry.gh_telemetry_state({}, str(path))
            self.assertFalse(state["config_disabled"])
            self.assertFalse(state["forced_off"])
            self.assertTrue(telemetry.gh_telemetry_state(
                {"GH_TELEMETRY": " False "})["forced_off"])
            self.assertTrue(telemetry.gh_telemetry_state(
                {"DO_NOT_TRACK": "1"})["forced_off"])

    def test_platformio_proof_needs_the_value(self):
        state = telemetry.platformio_telemetry_state(
            {"PLATFORMIO_SETTING_ENABLE_TELEMETRY": "no"},
            "enable_telemetry = Yes (no override)")
        self.assertTrue(state["env_forced_off"])
        self.assertFalse(state["settings_proof_off"])

    def test_aider_state_never_returns_file_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "analytics.json"
            path.write_text(json.dumps(
                {"opted_in": False, "api_key": "sk-secret"}),
                encoding="utf-8")
            state = telemetry.aider_analytics_state(str(path))
            self.assertEqual(state, {"persisted": True, "state": "opted out"})
            self.assertNotIn("sk-secret", json.dumps(state))

    def test_posture_bad_shapes(self):
        report = telemetry.posture_report(None, env="nope")
        self.assertIn("vscode_telemetryLevel", report)


class DoctorVerdictShapeTests(unittest.TestCase):
    def test_tool_count_shapes(self):
        self.assertEqual(doctor.tool_count_verdict(True, True, floor=0)[0],
                         "WARN")
        self.assertEqual(doctor.tool_count_verdict(5, 5, floor=1)[0], "PASS")

    def test_payload_negative_sizes_fail(self):
        self.assertEqual(
            doctor._tool_payload_verdict(5, 100, -50, -50, 0)[0], "FAIL")
        self.assertEqual(
            doctor._tool_payload_verdict(5, 100, 10, 10, 0)[0], "PASS")

    def test_mic_drop_shapes(self):
        self.assertEqual(doctor.mic_drop_verdict(-1, True)[0], "WARN")
        self.assertEqual(doctor.mic_drop_verdict(0, "false")[0], "WARN")
        self.assertEqual(doctor.mic_drop_verdict(0, True)[0], "PASS")
        self.assertEqual(doctor.mic_drop_verdict(2.5, True)[0], "WARN")

    def test_main_argv_shape_refuses(self):
        self.assertEqual(doctor.main("--check"), 2)
        self.assertEqual(doctor.main([123]), 2)


class DoctorCheckHonestyTests(unittest.TestCase):
    def test_presence_bad_shape_warns_not_crashes(self):
        fake = types.SimpleNamespace(autostart_enabled=lambda: "false")
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=fake):
            counts, out = run_check(doctor.check_presence)
        self.assertEqual(counts["WARN"], 1)
        self.assertIn("unreadable", out)

    def test_watchers_nan_readings_not_pass(self):
        fake = types.SimpleNamespace(
            watcher_health=lambda: {
                "psutil": True, "battery_present": True,
                "battery": (float("nan"), "false"),
                "load": (float("inf"), -5)})
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=fake):
            counts, out = run_check(doctor.check_watchers)
        self.assertNotIn("battery detected at nan", out)
        self.assertNotIn("load probe live", out)
        self.assertGreaterEqual(counts["WARN"], 2)

    def test_capability_empty_results_warn(self):
        fake = types.SimpleNamespace(run_probes=lambda include_vlm: [])
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=fake):
            counts, out = run_check(doctor.check_capability_probes)
        self.assertEqual(counts["WARN"], 1)
        self.assertIn("nothing was actually probed", out)

    def test_cdp_other_service_is_not_chrome(self):
        with mock.patch.object(doctor, "_cdp_is_chrome", return_value=False), \
                mock.patch.object(doctor, "_cdp_port_reachable",
                                  return_value=True):
            counts, out = run_check(doctor.check_real_chrome)
        self.assertEqual(counts["WARN"], 1)
        self.assertIn("did not identify as Chrome", out)

    def test_browser_host_string_origins_not_registered(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "browser_extension" / "com.vyuk.browser_host.json"
            manifest.parent.mkdir(parents=True)
            manifest.write_text(json.dumps({
                "name": "com.vyuk.browser_host", "type": "stdio",
                "path": "/x/host",
                "allowed_origins": "chrome-extension://"
                "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa/"}), encoding="utf-8")
            with mock.patch.object(doctor, "ROOT", root):
                counts, out = run_check(
                    doctor.check_browser_host, platform="win32")
        self.assertEqual(counts["WARN"], 1)
        self.assertIn("not registered", out)

    def test_mcp_false_string_and_bogus_transport(self):
        fake = types.SimpleNamespace(load_config=lambda: ({
            "a": {"enabled": "false", "transport": "stdio",
                  "command": "x"},
            "b": {"enabled": True, "transport": "carrier-pigeon"},
        }, {}))
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=fake):
            counts, out = run_check(doctor.check_mcp_servers)
        self.assertEqual(counts["PASS"], 0)
        self.assertEqual(counts["WARN"], 2)

    def test_home_assistant_and_world_false_strings(self):
        fake = types.SimpleNamespace(
            home_assistant_status=lambda: {"configured": "false",
                                           "host": "x"})
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=fake):
            counts, _ = run_check(doctor.check_home_assistant)
        self.assertEqual(counts["FAIL"], 1)
        fake = types.SimpleNamespace(is_connected=lambda: "false")
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=fake):
            counts, out = run_check(doctor.check_world)
        self.assertEqual(counts["PASS"], 0)
        self.assertIn("unreadable", out)

    def test_integrity_false_string_and_problems_block_pass(self):
        fake = types.SimpleNamespace(verify_install_tree=lambda root: {
            "ok": "false", "checked": 3, "problems": []})
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=fake):
            counts, _ = run_check(doctor.check_integrity)
        self.assertEqual(counts["WARN"], 1)
        fake = types.SimpleNamespace(verify_install_tree=lambda root: {
            "ok": True, "checked": 0, "problems": []})
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=fake):
            counts, _ = run_check(doctor.check_integrity)
        self.assertEqual(counts["WARN"], 1)

    def test_state_files_unreadable_warn_and_assets_empty_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data" / "download_state.json").write_text(
                "123", encoding="utf-8")
            with mock.patch.object(doctor, "ROOT", root):
                counts, _ = run_check(doctor.check_state_files)
            self.assertEqual(counts["WARN"], 1)
            assets = root / "gui" / "assets"
            assets.mkdir(parents=True)
            for name in ("vyuk_icon.png", "wake.wav", "sent.wav",
                         "done.wav", "error.wav"):
                (assets / name).write_bytes(b"")
            with mock.patch.object(doctor, "ROOT", root):
                counts, _ = run_check(doctor.check_assets)
            self.assertEqual(counts["FAIL"], 1)

    def test_data_probe_refuses_existing_symlink_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            victim = root / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            try:
                (root / "data" / ".doctor_probe").symlink_to(victim)
            except OSError:
                self.skipTest("symlinks unavailable")
            with mock.patch.object(doctor, "ROOT", root):
                counts, _ = run_check(doctor.check_data)
            self.assertEqual(counts["FAIL"], 1)
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    def test_secrets_plaintext_env_not_protected_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / ".env").write_text(
                "GEMINI_API_KEY=plain-secret-value\n", encoding="utf-8")
            store = types.SimpleNamespace(
                active_backend_name=lambda: "machine-key",
                envelope_backend=lambda text: None)
            token = types.SimpleNamespace(
                token_store_location=lambda name: "none")

            def fake_import(name):
                return token if "google_services_token" in name else store
            with mock.patch.object(doctor, "ROOT", root), \
                    mock.patch.object(doctor.importlib, "import_module",
                                      side_effect=fake_import):
                counts, out = run_check(doctor.check_secrets_storage)
        self.assertEqual(counts["WARN"], 1)
        self.assertIn("no protection envelope", out)
        self.assertNotIn("plain-secret-value", out)

    def test_failure_clusters_malformed_not_pass(self):
        fake = types.SimpleNamespace(
            mine_live_trace_clusters=lambda: {"clusters": "none"})
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=fake):
            counts, _ = run_check(doctor.check_failure_clusters)
        self.assertEqual(counts["WARN"], 1)

    def test_receipt_dispatched_false_string_not_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tool_receipts.jsonl"
            path.write_text(json.dumps({
                "type": "attempt", "receipt_id": "1",
                "dispatched": "false", "created_at": float("nan")}) + "\n",
                encoding="utf-8")
            scan = doctor.scan_receipt_store(path)
        self.assertEqual(scan["unknown_attempts"], 0)
        self.assertIsNone(scan["oldest"])


class CapabilityAndRepairTests(unittest.TestCase):
    def test_capability_for_false_strings_fallback(self):
        self.assertEqual(
            capability_probes.capability_for("false", "false", "all"),
            capability_probes.CAPABILITY_FALLBACK)
        self.assertIn("Everything",
                      capability_probes.capability_for(True, True, " all "))

    def test_summary_line_shapes(self):
        self.assertEqual(capability_probes.summary_line("x"),
                         "probes unreadable")
        self.assertIn("unknown", capability_probes.summary_line(
            [{"capability": "ocr", "status": "banana"}, "junk"]))

    def test_vlm_wrong_answer_fails(self):
        fake_assets = types.SimpleNamespace(vlm_ready=lambda: True)
        fake_client = types.SimpleNamespace(
            describe_frame_vlm=lambda image, prompt: "blue")
        with mock.patch.dict(sys.modules, {
                "core.voice.local_assets": fake_assets,
                "core.voice.local_client": fake_client}):
            result = capability_probes.probe_vlm()
        self.assertEqual(result["status"], "fail")

    def test_repair_preserves_executable_mode_and_reserved_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tree = root / "tree"
            pristine = root / "pristine"
            tree.mkdir()
            pristine.mkdir()
            (pristine / "tool").write_bytes(b"good")
            target = tree / "tool"
            target.write_bytes(b"bad!")
            target.chmod(0o755)
            manifest = {"files": {
                "tool": hashlib.sha256(b"good").hexdigest()}}
            report = asset_repair.repair_tree(tree, manifest, pristine)
            self.assertEqual(report.repaired, ["tool"])
            self.assertTrue(os.access(target, os.X_OK))
        with self.assertRaises(ValueError):
            asset_repair.load_manifest({"files": {"CON.txt": "0" * 64}})


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM") == "offscreen",
                     "offscreen Qt only")
class WorkerPageShapeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_check_counts_last_line_wins(self):
        from gui.doctor_worker import _parse_check_counts, _parse_report
        text = ("CHECK_SUMMARY: 99 PASS 0 WARN 0 FAIL\n"
                "CHECK_SUMMARY: 1 PASS 0 WARN 0 FAIL")
        self.assertEqual(_parse_check_counts(text)["PASS"], 1)
        self.assertEqual(_parse_report(None), ({"PASS": 0, "WARN": 0,
                                                "FAIL": 0}, []))

    def test_worker_string_selection_not_characters(self):
        from gui.doctor_worker import _DoctorWorker
        worker = _DoctorWorker(categories="runtime", checks="check_data")
        self.assertEqual(worker._categories, ["runtime"])
        self.assertEqual(worker._checks, ["check_data"])
        worker.deleteLater()

    def test_resilience_summary_false_strings(self):
        from gui.doctor_page import DoctorPage
        summary = DoctorPage._resilience_summary({
            "configured": "false", "tripped": "false",
            "fences": "abc", "libraries": "xy"}, "lines")
        self.assertIn("not yet configured", summary)
        self.assertNotIn("TRIPPED", summary)


if __name__ == "__main__":
    unittest.main()
