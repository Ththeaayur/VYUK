"""Phase 15, item 15.2 — fix the PC itself.

Ladders are tested with injected fakes (headless, no Windows);
the default wiring is tested only for honest behaviour on this
non-Windows machine (rungs fail with a reason, never a guess, and
nothing is executed). The admin-only fixes (sfc / DISM / chkdsk /
service restarts) are NAMED human steps — the test proves they
are never executed here.
"""

import datetime
import json
import pathlib
import tempfile
import unittest

from core import pc_fixer as pf
from core.machine_doctor import MachineDoctor, run_machine_doctor
from core.machine_doctor_wmi import (
    read_battery, read_disk, read_gpu, read_temperatures,
    run_machine_doctor_with_wmi, wmi_readers,
)
from core.skills_network_wifi_net import (
    restart_wifi_adapter, wifi_adapter_state,
)


def _ok(measured, detail=""):
    return {"ok": True, "measured": measured, "detail": detail}


def _fail(measured, detail=""):
    return {"ok": False, "measured": measured, "detail": detail}


class TestLadderEngine(unittest.TestCase):
    def test_fix_that_works_is_listed_with_before_after(self):
        state = {"dns": False}

        def check_dns():
            return _ok("google.com resolves") if state["dns"] else _fail(
                "google.com does not resolve")

        def flush():
            state["dns"] = True
            return {"ok": True, "measured": "DNS cache flushed"}

        report = pf.new_fix_report("wifi")
        pf.run_ladder(
            [{"name": "DNS lookup", "check": check_dns,
              "fix": {"name": "flush the DNS cache",
                      "system_changing": False,
                      "confirm_prompt": "Flush the DNS cache?",
                      "run": flush}, "human": None}],
            confirm_fn=lambda prompt: True, report=report)
        self.assertEqual(len(report["fixed"]), 1)
        self.assertEqual(report["fixed"][0]["before"],
                         "google.com does not resolve")
        self.assertEqual(report["fixed"][0]["after"],
                         "google.com resolves")
        self.assertIn("re-ran", report["fixed"][0]["verified_how"])
        self.assertEqual(report["tried_didnt_help"], [])
        self.assertEqual(report["needs_you"], [])

    def test_fix_that_does_not_help_is_tried_never_retried(self):
        calls = {"n": 0}

        def check():
            return _fail("still broken")

        def fix():
            calls["n"] += 1
            return {"ok": True, "measured": "fix ran"}

        report = pf.new_fix_report("wifi")
        pf.run_ladder(
            [{"name": "a rung", "check": check,
              "fix": {"name": "a fix", "system_changing": False,
                      "confirm_prompt": "Try it?", "run": fix},
              "human": None}],
            confirm_fn=lambda prompt: True, report=report)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(len(report["fixed"]), 0)
        self.assertEqual(len(report["tried_didnt_help"]), 1)
        self.assertEqual(report["tried_didnt_help"][0]["reason"],
                         "the fix ran but the re-check still fails")

    def test_confirm_no_ends_the_rung_only(self):
        ran = {"fix": False, "second": False}

        def check():
            return _fail("broken")

        ladder = [
            {"name": "first", "check": check,
             "fix": {"name": "fix one", "system_changing": False,
                     "confirm_prompt": "Fix one?",
                     "run": lambda: ran.__setitem__("fix", True) or {"ok": True, "measured": "x"}},
             "human": None},
            {"name": "second", "check": lambda: _ok("fine"),
             "fix": None, "human": None},
        ]
        report = pf.new_fix_report("wifi")
        pf.run_ladder(ladder, confirm_fn=lambda prompt: False,
                      report=report)
        self.assertFalse(ran["fix"])
        self.assertEqual(len(report["needs_you"]), 1)
        self.assertIn("not confirmed", report["needs_you"][0]["why"])

    def test_restore_point_failure_blocks_a_system_changing_fix(self):
        ran = {"fix": False}

        def check():
            return _fail("adapter off")

        report = pf.new_fix_report("wifi")
        pf.run_ladder(
            [{"name": "adapter", "check": check,
              "fix": {"name": "restart the adapter",
                      "system_changing": True,
                      "confirm_prompt": "Restart it?",
                      "run": lambda: ran.__setitem__("fix", True) or {"ok": True, "measured": "x"}},
              "human": None}],
            confirm_fn=lambda prompt: True,
            restore_fn=lambda: False, report=report)
        self.assertFalse(ran["fix"])
        self.assertEqual(report["fixed"], [])
        self.assertEqual(len(report["needs_you"]), 1)
        self.assertIn("restore point", report["needs_you"][0]["why"])

    def test_restore_point_is_not_needed_for_a_non_system_fix(self):
        restored = {"n": 0}

        def check():
            return _fail("dns broken")

        def fix():
            return {"ok": True, "measured": "flushed"}

        # The check passes after the fix only if the state flips.
        state = {"ok": False}

        def check2():
            return _ok("resolves") if state["ok"] else _fail("dns broken")

        def fix2():
            state["ok"] = True
            return {"ok": True, "measured": "flushed"}

        report = pf.new_fix_report("wifi")
        pf.run_ladder(
            [{"name": "dns", "check": check2,
              "fix": {"name": "flush dns", "system_changing": False,
                      "confirm_prompt": "Flush?", "run": fix2},
              "human": None}],
            confirm_fn=lambda prompt: True,
            restore_fn=lambda: restored.__setitem__("n", restored["n"] + 1) or True,
            report=report)
        self.assertEqual(restored["n"], 0)
        self.assertEqual(len(report["fixed"]), 1)

    def test_diagnostic_rung_records_evidence_not_needs_you(self):
        report = pf.new_fix_report("crash")
        pf.run_ladder(
            [{"name": "crash evidence", "check": lambda: _fail("Error 42 at 14:02"),
              "fix": None, "diagnostic": True, "human": None}],
            report=report)
        self.assertEqual(report["needs_you"], [])
        self.assertEqual(len(report["evidence"]), 1)
        self.assertIn("Error 42", report["evidence"][0]["measured"])


class TestCrashLoopGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.history = pathlib.Path(self.tmp.name) / "history.json"

    def tearDown(self):
        self.tmp.cleanup()

    def _seed_fixed(self, symptom="wifi"):
        now = datetime.datetime.now()
        self.history.write_text(json.dumps(
            [{"symptom": symptom, "status": "fixed",
              "at": now.isoformat(timespec="seconds")}]),
            encoding="utf-8")

    def test_same_symptom_within_24h_is_diagnose_only(self):
        self._seed_fixed()
        ran = {"fix": False}
        ladder = [{"name": "dns",
                   "check": lambda: _fail("dns broken"),
                   "fix": {"name": "flush", "system_changing": False,
                           "confirm_prompt": "Flush?",
                           "run": lambda: ran.__setitem__("fix", True) or {"ok": True, "measured": "x"}},
                   "human": None}]
        result = pf.fix_pc("wifi", ladders=[ladder],
                           confirm_fn=lambda prompt: True,
                           history_path=self.history)
        self.assertFalse(ran["fix"])
        self.assertTrue(result["report"]["diagnose_only"])
        self.assertTrue(result["report"]["came_back"])
        self.assertIn("came back", result["speech"])
        self.assertEqual(result["report"]["fixed"], [])

    def test_symptom_after_24h_is_fixed_normally(self):
        now = datetime.datetime.now()
        old = now - datetime.timedelta(hours=25)
        self.history.write_text(json.dumps(
            [{"symptom": "wifi", "status": "fixed",
              "at": old.isoformat(timespec="seconds")}]),
            encoding="utf-8")
        state = {"ok": False}

        def check():
            return _ok("resolves") if state["ok"] else _fail("dns broken")

        def fix():
            state["ok"] = True
            return {"ok": True, "measured": "flushed"}

        ladder = [{"name": "dns", "check": check,
                   "fix": {"name": "flush", "system_changing": False,
                           "confirm_prompt": "Flush?", "run": fix},
                   "human": None}]
        result = pf.fix_pc("wifi", ladders=[ladder],
                           confirm_fn=lambda prompt: True,
                           history_path=self.history)
        self.assertEqual(len(result["report"]["fixed"]), 1)
        self.assertFalse(result["report"]["came_back"])


class TestFixPcDispatcher(unittest.TestCase):
    def test_unknown_symptom_is_reported_not_raised(self):
        result = pf.fix_pc("haunted")
        self.assertFalse(result["ok"])
        self.assertEqual(result["report"]["status"], "needs_you")
        self.assertIn("don't know that symptom",
                      result["report"]["needs_you"][0]["why"])

    def test_crash_without_an_app_asks_which_app(self):
        result = pf.fix_pc("crash")
        self.assertFalse(result["ok"])
        self.assertIn("which app", result["report"]["needs_you"][0]["why"])

    def test_report_lists_what_was_not_touched(self):
        result = pf.fix_pc("wifi", ladders=[],
                           history_path=pathlib.Path(
                               tempfile.mkdtemp()) / "h.json")
        self.assertIn("drivers (machine_doctor reports them; only a human changes them)",
                      result["report"]["didnt_touch"])
        self.assertTrue(any("system files" in item for item in
                            result["report"]["didnt_touch"]))
        self.assertTrue(any("services" in item for item in
                            result["report"]["didnt_touch"]))

    def test_machine_doctor_warnings_join_the_report_as_needs_you(self):
        def doctor():
            return {"overall": "warn", "warnings": [
                {"sensor": "battery", "value": 30.0, "unit": "pct_wear",
                 "source": "test", "threshold": 25.0,
                 "message": "Battery wear 30.0%"}]}

        result = pf.fix_pc("wifi", ladders=[],
                           machine_doctor_fn=doctor,
                           history_path=pathlib.Path(
                               tempfile.mkdtemp()) / "h.json")
        self.assertTrue(any("battery" in entry["what"]
                            for entry in result["report"]["needs_you"]))


class TestNoAdminExecution(unittest.TestCase):
    def test_no_subprocess_or_shell_execution_in_the_fixer(self):
        text = pathlib.Path(pf.__file__).read_text(encoding="utf-8")
        # The docstring names "subprocess" in prose ("makes no
        # subprocess call at all") — check the code, not the prose:
        # no import, no run/Popen/system call anywhere.
        self.assertNotIn("import subprocess", text)
        self.assertNotIn("subprocess.run", text)
        self.assertNotIn("subprocess.Popen", text)
        self.assertNotIn("os.system", text)
        self.assertNotIn("Popen", text)
        self.assertNotIn("_run([", text)
        # The commands are NAMED in needs_you text only — naming is
        # not running. Prove the naming exists and no execution
        # path can reach it: no rung's fix run() calls a shell.
        self.assertIn("sfc /scannow", text)
        self.assertIn("DISM", text)
        self.assertIn("chkdsk", text)

    def test_human_steps_name_the_admin_commands(self):
        self.assertIn("sfc /scannow", pf.HUMAN_STEP_SFC["next_step"])
        self.assertIn("DISM", pf.HUMAN_STEP_DISM["next_step"])
        self.assertIn("chkdsk", pf.HUMAN_STEP_CHKDSK["next_step"])
        self.assertIn("administrator", pf.HUMAN_STEP_ADMIN["why"])


class TestMachineDoctorWiring(unittest.TestCase):
    def test_wmi_readers_return_none_on_this_non_windows_machine(self):
        # This Linux box has no WMI: every reader is unknown, never
        # a guess and never an exception.
        self.assertIsNone(read_battery())
        self.assertIsNone(read_disk())
        self.assertIsNone(read_gpu())
        self.assertIsNone(read_temperatures())
        self.assertEqual(set(wmi_readers()),
                         {"battery", "disk", "gpu", "temperatures"})

    def test_doctor_with_wmi_readers_reports_unknown_not_alarm(self):
        result = run_machine_doctor_with_wmi()
        self.assertEqual(result["overall"], "unknown")
        self.assertEqual(result["warnings"], [])

    def test_thresholds_unchanged_battery_and_temperature(self):
        # Battery 30% wear warns (threshold 25); 10% does not.
        worn = run_machine_doctor(readers={
            "battery": lambda: {"design_capacity_mwh": 100,
                                "full_charge_mwh": 70, "source": "test"},
            "disk": lambda: None, "gpu": lambda: None,
            "temperatures": lambda: None})
        self.assertEqual(worn["overall"], "warn")
        healthy = run_machine_doctor(readers={
            "battery": lambda: {"design_capacity_mwh": 100,
                                "full_charge_mwh": 90, "source": "test"},
            "disk": lambda: None, "gpu": lambda: None,
            "temperatures": lambda: None})
        self.assertEqual(healthy["overall"], "ok")
        hot = run_machine_doctor(readers={
            "battery": lambda: None, "disk": lambda: None,
            "gpu": lambda: None,
            "temperatures": lambda: [{"sensor": "cpu", "value_c": 96,
                                      "source": "test"}]})
        self.assertEqual(hot["overall"], "warn")
        warm = run_machine_doctor(readers={
            "battery": lambda: None, "disk": lambda: None,
            "gpu": lambda: None,
            "temperatures": lambda: [{"sensor": "cpu", "value_c": 90,
                                      "source": "test"}]})
        self.assertEqual(warm["overall"], "ok")

    def test_unknown_sensors_never_alarm(self):
        result = MachineDoctor().run()
        self.assertEqual(result["overall"], "unknown")
        self.assertEqual(result["warnings"], [])


class TestWifiRungs(unittest.TestCase):
    def test_adapter_state_is_honest_on_non_windows(self):
        text = wifi_adapter_state()
        self.assertIn("not Windows", text)

    def test_adapter_restart_needs_confirmation(self):
        text = restart_wifi_adapter(confirm=False)
        self.assertIn("needs the user's OK in VYUK's window", text)
        self.assertNotIn("confirm=true", text)

    def test_adapter_restart_is_honest_on_non_windows(self):
        text = restart_wifi_adapter(confirm=True)
        self.assertIn("not Windows", text)

    def test_default_wifi_ladder_fails_honestly_on_linux(self):
        ladder = pf.default_wifi_rungs()
        report = pf.new_fix_report("wifi")
        pf.run_ladder(ladder, confirm_fn=lambda prompt: False,
                      report=report)
        # Nothing ran (no confirms), nothing crashed, and the
        # report says what needs a human instead of pretending.
        self.assertEqual(report["fixed"], [])
        self.assertTrue(report["needs_you"])


class TestDefaultDiskLadder(unittest.TestCase):
    def test_default_disk_ladder_runs_without_crashing_on_linux(self):
        ladder = pf.default_disk_rungs()
        report = pf.new_fix_report("disk")
        pf.run_ladder(ladder, confirm_fn=lambda prompt: False,
                      report=report)
        self.assertEqual(report["fixed"], [])


if __name__ == "__main__":
    unittest.main()
