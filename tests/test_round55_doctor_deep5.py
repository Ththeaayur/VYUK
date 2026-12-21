import io
import json
import os
import stat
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

import doctor
from core.machine_doctor import run_machine_doctor


def run_check(fn, *args, **kwargs):
    doctor._counts.update(PASS=0, WARN=0, FAIL=0)
    doctor._check_outcomes.clear()
    doctor._CURRENT_CHECK_NAME = fn.__name__
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(*args, **kwargs)
    return dict(doctor._counts), buf.getvalue()


class PayloadRouterTests(unittest.TestCase):
    def test_payload_zero_and_huge_budget_fail(self):
        self.assertEqual(
            doctor._tool_payload_verdict(0, 240000, 0, 0, 0)[0],
            "FAIL")
        self.assertEqual(
            doctor._tool_payload_verdict(
                934, 10 ** 12, 10 ** 9, 10 ** 9, 0)[0], "FAIL")
        self.assertEqual(
            doctor._tool_payload_verdict(
                934, 240000, 139091, 209453, 1000)[0], "PASS")

    def test_router_requires_unique_toolbox(self):
        decls = [{"name": "habit_track"}] * 60
        toolbox = types.SimpleNamespace(
            router_declarations=lambda tools: decls,
            use_toolbox=lambda **kw: "habit_track schema")
        tools_mod = types.SimpleNamespace(tools=object())

        def fake_import(name):
            return toolbox if "toolbox" in name else tools_mod
        with mock.patch.object(doctor.importlib, "import_module",
                               side_effect=fake_import):
            counts, out = run_check(doctor.check_tool_router)
        self.assertEqual(counts["FAIL"], 1)
        self.assertEqual(counts["PASS"], 0)


class DepsBrowserHostTests(unittest.TestCase):
    def test_namespace_spec_not_installed(self):
        spec = types.SimpleNamespace(
            origin=None, submodule_search_locations=["/tmp/x"],
            loader=None)
        with mock.patch.object(doctor.importlib.util, "find_spec",
                               return_value=spec):
            counts, _ = run_check(doctor.check_deps)
        self.assertEqual(counts["PASS"], 0)
        self.assertEqual(counts["FAIL"] + counts["WARN"],
                         len(doctor._DEPS))

    def test_browser_host_fake_launcher_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "browser_extension").mkdir()
            (root / "browser_extension"
             / "com.vyuk.browser_host.json").write_text(json.dumps({
                 "name": "com.vyuk.browser_host", "type": "stdio",
                 "path": "/nonexistent/evil.exe",
                 "allowed_origins": [
                     "chrome-extension://" + "a" * 32 + "/"]}),
                encoding="utf-8")
            with mock.patch.object(doctor, "ROOT", root):
                counts, out = run_check(
                    doctor.check_browser_host, platform="win32")
        self.assertEqual(counts["WARN"], 1)
        self.assertEqual(counts["PASS"], 0)
        self.assertIn("not registered", out)

    def test_browser_host_duplicate_keys_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "browser_extension").mkdir()
            (root / "browser_extension"
             / "com.vyuk.browser_host.json").write_text(
                 '{"name":"com.vyuk.browser_host",'
                 '"name":"com.vyuk.browser_host","type":"stdio",'
                 '"path":"C:/VYUK/host_launcher.exe",'
                 '"allowed_origins":["chrome-extension://'
                 + "a" * 32 + '/"]}', encoding="utf-8")
            with mock.patch.object(doctor, "ROOT", root):
                counts, _ = run_check(
                    doctor.check_browser_host, platform="win32")
        self.assertEqual(counts["WARN"], 1)
        self.assertEqual(counts["PASS"], 0)


class McpHaMemoryTests(unittest.TestCase):
    def test_mcp_remote_needs_url_and_real_auth(self):
        for cfg in ({"transport": "http", "auth": "false"},
                    {"transport": "http",
                     "url": "https://example.com/mcp",
                     "auth": "false"},
                    {"transport": "http", "url": "not-a-url"}):
            mod = types.SimpleNamespace(
                load_config=lambda cfg=cfg: ({"s": cfg}, {}))
            with mock.patch.object(doctor.importlib,
                                   "import_module",
                                   return_value=mod):
                counts, _ = run_check(doctor.check_mcp_servers)
            self.assertEqual(counts["WARN"], 1, cfg)
            self.assertEqual(counts["PASS"], 0, cfg)

    def test_ha_configured_without_host_fails_plainly(self):
        mod = types.SimpleNamespace(
            home_assistant_status=lambda: {"configured": True})
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=mod):
            counts, out = run_check(doctor.check_home_assistant)
        self.assertEqual(counts["FAIL"], 1)
        self.assertIn("names no host", out)

    def test_memory_junk_tier_warns_not_crashes(self):
        assets = types.SimpleNamespace(
            effective_model=lambda: "junk")
        with mock.patch.object(doctor.importlib, "import_module",
                               return_value=assets):
            counts, out = run_check(doctor.check_memory_profile)
        self.assertEqual(counts["WARN"], 1)
        self.assertIn("unreadable shape", out)


class VoiceOcrTests(unittest.TestCase):
    def test_ocr_fake_file_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "tesseract"
            path.write_text("hello", encoding="utf-8")
            path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            la = types.SimpleNamespace(
                tesseract_path=lambda: str(path))
            with mock.patch.object(doctor.importlib,
                                   "import_module",
                                   return_value=la):
                counts, _ = run_check(doctor.check_ocr_engine)
        self.assertEqual(counts["WARN"], 1)
        self.assertEqual(counts["PASS"], 0)

    def test_piper_empty_voice_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            voice = Path(tmp) / "v.onnx"
            voice.write_bytes(b"")
            cfg = Path(tmp) / "v.onnx.json"
            cfg.write_text("{}", encoding="utf-8")
            la = types.SimpleNamespace(
                piper_paths=lambda: (voice, cfg),
                piper_ready=lambda: True)
            with mock.patch.object(doctor.importlib,
                                   "import_module",
                                   return_value=la):
                counts, _ = run_check(doctor.check_piper_voice)
        self.assertEqual(counts["WARN"], 1)
        self.assertEqual(counts["PASS"], 0)


class MicDropCloudStateTests(unittest.TestCase):
    def test_mic_drop_log_anchored_and_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "activity.log"
            path.write_text(
                "user said dropped 777 mic chunk please\n"
                "[Audio] Mic queue full: dropped "
                + "9" * 5000 + " mic chunk(s) this session\n",
                encoding="utf-8")
            self.assertIsNone(doctor._last_logged_mic_drops(path))
            path.write_text(
                "[Audio] Mic queue full: dropped 12 mic "
                "chunk(s) this session — speech may have been "
                "clipped.\n", encoding="utf-8")
            self.assertEqual(
                doctor._last_logged_mic_drops(path), 12)

    def test_cloud_unknown_rest_warns_not_fails(self):
        cfgmod = types.SimpleNamespace(config=types.SimpleNamespace(
            api_key="k", model_name="m"))
        diag = types.SimpleNamespace(
            diagnose_cloud=lambda k, m: {
                "rest": {"status": "unknown", "kind": "?",
                         "detail": "?"},
                "live": {"status": "pass", "kind": "ok",
                         "detail": "ok"},
                "tier": "?", "tier_note": "?"})

        def fake_import(name):
            return diag if "cloud_diag" in name else cfgmod
        with mock.patch.object(doctor.importlib, "import_module",
                               side_effect=fake_import):
            counts, _ = run_check(doctor.check_cloud_doors)
        self.assertEqual(counts["WARN"], 1)
        self.assertEqual(counts["FAIL"], 0)

    def test_state_duplicate_keys_warn(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data" / "download_state.json").write_text(
                '{"a": 1, "a": 2}', encoding="utf-8")
            with mock.patch.object(doctor, "ROOT", root):
                counts, _ = run_check(doctor.check_state_files)
        self.assertEqual(counts["WARN"], 1)
        self.assertEqual(counts["PASS"], 0)


class MachineDoctorShapeTests(unittest.TestCase):
    def test_implausible_temperature_unknown(self):
        result = run_machine_doctor({
            "temperatures": lambda: [
                {"sensor": "cpu", "value_c": -500}]})
        self.assertEqual(
            result["temperatures"][0]["status"], "unknown")
        self.assertIsNone(result["temperatures"][0]["value_c"])
        self.assertEqual(result["overall"], "unknown")

    def test_junk_sensor_fields_cleaned(self):
        result = run_machine_doctor({
            "disk": lambda: {
                "smart_status": "ok",
                "reallocated_sectors": -3,
                "pending_sectors": "many",
                "source": "wmi\u202eevil"},
            "gpu": lambda: [{
                "name": "gpu\n[PASS] forged",
                "driver_version": "1.0",
                "source": "x" * 500}]})
        self.assertIsNone(result["disk"]["reallocated_sectors"])
        self.assertIsNone(result["disk"]["pending_sectors"])
        self.assertNotIn("\u202e", result["disk"]["source"])
        self.assertNotIn("\n", result["gpus"][0]["name"])
        self.assertLessEqual(len(result["gpus"][0]["source"]), 200)


if __name__ == "__main__":
    unittest.main()
