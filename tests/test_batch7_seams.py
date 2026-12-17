import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[1]

import types as _types

if "voice_assistant" not in sys.modules:
    _pkg = _types.ModuleType("voice_assistant")
    _pkg.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = _pkg


class ResultShapeTests(unittest.TestCase):
    def test_describe_unknown_is_error_dict(self):
        from core.funnel.toolbox_findcall import _describe

        class Registry:
            def get_declarations(self):
                return []

        result = _describe(Registry(), "no_such_tool_xyz")
        self.assertIsInstance(result, dict)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["kind"], "unknown_tool")

    def test_use_toolbox_bad_action_is_error_dict(self):
        from core.funnel.toolbox_findcall import use_toolbox

        result = use_toolbox(action="bogus")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["kind"], "validation")

    def test_failure_text_openers(self):
        from core.funnel.tool_result import is_failure_text

        self.assertTrue(is_failure_text("Error: it broke"))
        self.assertTrue(is_failure_text("Download failed: no route"))
        self.assertFalse(is_failure_text("Done - 3 files copied"))


class ManifestAndInstallerTests(unittest.TestCase):
    def test_manifest_statuses(self):
        manifest = json.loads(
            (ROOT / "installer/runtime_manifest.json").read_text())
        by_path = {e["path"]: e["status"] for e in manifest["entries"]}
        self.assertEqual(by_path["assets/ocr/tesseract.exe"], "verified")
        self.assertEqual(by_path["assets/ocr/*.dll"], "verified")
        self.assertEqual(
            by_path["assets/reflex_clicker.html"], "verified")
        self.assertEqual(
            by_path["_internal/plugins/stock_ticker.py"], "verified")
        self.assertEqual(
            by_path["_internal/plugins/crypto_price.py"], "verified")
        pending = [p for p, s in by_path.items()
                   if s == "pending-staging"]
        self.assertEqual(pending, [])
        self.assertEqual(
            by_path["_internal/python/python.exe"], "verified")
        self.assertNotIn(
            "convention", {e["status"] for e in manifest["entries"]})

    def test_iss_run_order_and_no_dangling_registry(self):
        iss = (ROOT / "installer/vyuk.iss").read_text()
        self.assertNotIn("[Registry]", iss)
        self.assertLess(iss.index("--register-browser-host"),
                        iss.index("--voice-setup"))

    def test_lite_pack_table_matches_slim(self):
        from core.install_polish import LITE_PACK_FILES

        paths = [row[0] for row in LITE_PACK_FILES]
        self.assertFalse(any("gguf" in p for p in paths))
        self.assertFalse(any("amy" in p for p in paths))
        self.assertFalse(any("vosk" in p for p in paths))
        self.assertIn("whisper", paths)


class FacadeAndProvenanceTests(unittest.TestCase):
    def test_facade_exports(self):
        from core import gui_facade

        self.assertIn("accepts_confirmation", gui_facade.__all__)
        self.assertIn("consume_owner_read_refused", gui_facade.__all__)
        self.assertTrue(callable(gui_facade.accepts_confirmation))
        self.assertTrue(callable(gui_facade.consume_owner_read_refused))

    def test_sync_folder_provenance(self):
        from core.funnel.tools_gate_taint import _UNTRUSTED_PRODUCERS

        self.assertEqual(_UNTRUSTED_PRODUCERS["sync_folder"],
                         "filenames")


class CoachTests(unittest.TestCase):
    def test_whatsapp_online_build_local(self):
        from core import coach

        by_task = {e["task"]: e for e in coach.EXAMPLES}
        self.assertEqual(
            by_task["Send a WhatsApp message"]["needs"], "online")
        self.assertEqual(by_task["Build an app"]["needs"], "local")
        offline = coach.suggest(signed_in=True, online=False,
                                limit=20)
        tasks = {e["task"] for e in offline}
        self.assertNotIn("Send a WhatsApp message", tasks)
        signed_out = coach.suggest(signed_in=False, online=True,
                                   limit=20)
        tasks = {e["task"] for e in signed_out}
        self.assertIn("Send a WhatsApp message", tasks)
        coding = coach.suggest(foreground="Visual Studio Code",
                               signed_in=False, online=False,
                               limit=20)
        tasks = {e["task"] for e in coding}
        self.assertIn("Build an app", tasks)

    def test_context_suggestions(self):
        from core import coach

        picked = coach.suggest(
            foreground="Microsoft Excel budget", signed_in=True)
        self.assertTrue(any(
            e["context"] == "spreadsheet" for e in picked))

    def test_live_stop_note_honest(self):
        from core import coach
        from core.wave4e_voice_tools import what_can_i_say

        self.assertIn("not checked on this PC", coach.LIVE_STOP_NOTE)
        self.assertEqual(what_can_i_say("how do I stop you"),
                         coach.LIVE_STOP_NOTE)


class CitizenshipTests(unittest.TestCase):
    def test_close_quits_and_uninstall_current(self):
        from gui.pf_citizenship import (
            citizenship_model, clean_uninstall_info)

        checks = {c.check_id: c for c in citizenship_model()}
        self.assertEqual(checks["close_to_tray"].status, "on")
        self.assertIn("quits", checks["close_to_tray"].title)
        info = clean_uninstall_info()
        self.assertEqual(info["owed"], "")
        self.assertIn("uninstaller", info["manual_steps"])


class PhoneLinkPollTests(unittest.TestCase):
    def test_poll_until_retries_then_succeeds(self):
        from core.phone_link import _poll_until

        calls = {"n": 0}
        clock = {"t": 0.0}

        def probe():
            calls["n"] += 1
            return "ok" if calls["n"] >= 3 else None

        result, attempts = _poll_until(
            probe, timeout=5.0, interval=0.5,
            sleep=lambda s: clock.__setitem__("t", clock["t"] + s),
            clock=lambda: clock["t"])
        self.assertEqual(result, "ok")
        self.assertEqual(attempts, 3)

    def test_poll_until_times_out(self):
        from core.phone_link import _poll_until

        clock = {"t": 0.0}
        result, attempts = _poll_until(
            lambda: None, timeout=1.0, interval=0.5,
            sleep=lambda s: clock.__setitem__("t", clock["t"] + s),
            clock=lambda: clock["t"])
        self.assertIsNone(result)
        self.assertGreaterEqual(attempts, 2)

    def test_click_any_polls_variants(self):
        from core.phone_link import WindowsPhoneLinkDriver

        driver = WindowsPhoneLinkDriver()
        driver._poll_timeout = 2.0
        driver._poll_interval = 0.1
        clock = {"t": 0.0}
        driver._sleep = lambda s: clock.__setitem__(
            "t", clock["t"] + s)
        driver._clock = lambda: clock["t"]
        seen = []

        def fake_click(name, control_type=""):
            seen.append(name)
            if name == "Voice call" and seen.count(name) >= 2:
                return True, "clicked"
            return False, "0 match"

        driver._uia_click = fake_click
        with mock.patch("core.phone_link.sys.platform", "win32"):
            ok, detail = driver._click_any(("Call", "Voice call"))
        self.assertTrue(ok)
        self.assertGreaterEqual(seen.count("Voice call"), 2)


class DoctorFrozenTests(unittest.TestCase):
    def test_frozen_without_bundled_python_refuses_subprocess(self):
        from gui.doctor_worker import _doctor_interpreter

        doctor_py = ROOT / "doctor.py"
        with mock.patch.object(sys, "frozen", True, create=True):
            with mock.patch(
                    "core.brain.proof_chains.bundled_python_path",
                    return_value=None):
                self.assertIsNone(_doctor_interpreter(doctor_py))

    def test_missing_doctor_file_refuses_subprocess(self):
        from gui.doctor_worker import _doctor_interpreter

        self.assertIsNone(
            _doctor_interpreter(ROOT / "no_such_doctor.py"))


class GuiSeamSourceTests(unittest.TestCase):
    def test_refresh_home_shadowing_gone(self):
        learned = (ROOT / "gui/window_memory_learned.py").read_text()
        self.assertNotIn("def _refresh_home(self)", learned)
        self.assertIn("_refresh_briefing_from_reminders", learned)

    def test_chat_cap_scales_with_mode(self):
        src = (ROOT / "gui/window_chat_bubbles.py").read_text()
        self.assertIn('getattr(self, "_chat_mode", False)', src)
        self.assertIn("min(820, int(vw * 0.86))", src)
        self.assertIn("min(560, int(vw * 0.78))", src)
        shell = (ROOT / "gui/window_shell_assistant.py").read_text()
        self.assertIn("chat_empty_state", shell)

    def test_telemetry_cadence_by_page(self):
        src = (ROOT / "gui/window_services_speech.py").read_text()
        self.assertIn("def _telemetry_interval_ms", src)
        self.assertIn("return 250", src)
        self.assertIn(
            "self.audio_timer.start(self._telemetry_interval_ms())",
            src)


if __name__ == "__main__":
    unittest.main()
