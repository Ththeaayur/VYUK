"""Phase 15, item 15.1 — work while you're away.

An away job is a TaskLedger task (the memory) + a manifest (the
permission), created together; every run ends in exactly one
report built from ledger-verified outcomes, saved as a file and
spoken from that same record. Tests run headless on temp dirs —
no engine, no registry, no Windows.
"""

import datetime
import json
import pathlib
import sys
import tempfile
import types as _types_mod
import unittest
from pathlib import Path

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# voice_assistant.* alias (mirrors test_startup_recovery): the
# shipped install is laid out as the voice_assistant package; the
# lab tree is top-level core/ + gui/. Installed at import time,
# before importing gui.pending_recovery.
_VA_SNAPSHOT = {k: v for k, v in sys.modules.items()
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")}
_pkg = _types_mod.ModuleType("voice_assistant")
_pkg.__path__ = [str(ROOT)]
_core_alias = _types_mod.ModuleType("voice_assistant.core")
_core_alias.__path__ = [str(ROOT / "core")]
sys.modules["voice_assistant"] = _pkg
sys.modules["voice_assistant.core"] = _core_alias


def tearDownModule():
    global _VA_SNAPSHOT
    # Only remove the alias entries THIS module installed. All test
    # modules are imported before any tests run, so a later module
    # (e.g. test_startup_recovery) may have replaced these entries
    # with its own alias objects — deleting those breaks its tests
    # (ModuleNotFoundError: No module named 'voice_assistant').
    for key, mine in (("voice_assistant", _pkg),
                      ("voice_assistant.core", _core_alias)):
        if sys.modules.get(key) is mine:
            del sys.modules[key]
    if _VA_SNAPSHOT is not None:
        for key, value in _VA_SNAPSHOT.items():
            if key not in sys.modules:
                sys.modules[key] = value
    _VA_SNAPSHOT = None


from core import scheduled_agents as sa
from core.brain.task_ledger import TaskLedger


class _FakeRegistry:
    """A funnel stand-in: get_declarations + execute."""

    def __init__(self, tools):
        self.tools = tools
        self.calls = []

    def get_declarations(self):
        return [{"name": name, "parameters": {"properties": {},
                                              "additionalProperties": False}}
                for name in self.tools]

    def execute(self, name, args):
        self.calls.append((name, dict(args)))
        fn = self.tools.get(name)
        if fn is None:
            return {"status": "error", "kind": "unknown_tool",
                    "message": "unknown tool %r" % name}
        return fn(args)


class _FakeLedger:
    def __init__(self):
        self.events = []

    def append(self, kind, data):
        self.events.append((kind, dict(data)))
        return "evt-%d" % len(self.events)


class _AwayCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name) / "data"
        self.data_dir.mkdir()
        self.manifests_file = self.data_dir / "manifests.json"
        self._orig_manifests_path = sa.manifests_path
        self._orig_data_dir = sa._DATA_DIR
        self._orig_ledger = sa._ledger
        sa.manifests_path = lambda: self.manifests_file
        sa._DATA_DIR = self.data_dir
        self.ledger = _FakeLedger()
        sa._ledger = self.ledger
        self.task_ledger = TaskLedger(
            path=self.data_dir / "task_ledger.json")
        self.known = {"read_file", "get_system_info", "summarise_text",
                      "send_email", "delete_file", "speak_text"}

    def tearDown(self):
        sa.manifests_path = self._orig_manifests_path
        sa._DATA_DIR = self._orig_data_dir
        sa._ledger = self._orig_ledger
        self.tmp.cleanup()

    def _read_steps(self):
        return [{"tool": "read_file", "args": {"path": "a.txt"},
                 "label": "read a.txt"},
                {"tool": "get_system_info", "args": {},
                 "label": "system info"}]


class TestCreateAwayJob(_AwayCase):
    def test_creates_ledger_task_and_manifest_together(self):
        result = sa.create_away_job(
            "away-1", "Tidy downloads", self._read_steps(),
            ledger=self.task_ledger, known_tools=self.known)
        self.assertTrue(result["ok"], result)
        record = self.task_ledger.get(result["task_id"])
        self.assertIsNotNone(record)
        self.assertEqual(record.get("classification"), "away")
        self.assertEqual(len(record.get("steps") or []), 2)
        manifest, err = sa.get_manifest("away-1")
        self.assertIsNone(err)
        self.assertEqual(manifest["payload"]["kind"], "away")
        self.assertEqual(manifest["payload"]["ledger_task_id"],
                         result["task_id"])
        self.assertEqual(manifest["allowed_tools"],
                         ["get_system_info", "read_file"])

    def test_manifest_store_failure_rolls_the_ledger_task_back(self):
        # A manifests store that cannot be written: no manifest AND
        # no live ledger task may survive.
        self.manifests_file.parent.mkdir(parents=True, exist_ok=True)
        self.manifests_file.write_text("{not json", encoding="utf-8")
        result = sa.create_away_job(
            "away-2", "Tidy downloads", self._read_steps(),
            ledger=self.task_ledger, known_tools=self.known)
        self.assertFalse(result["ok"])
        record = self.task_ledger.get(result.get("task_id") or "")
        self.assertIsNone(record)
        live = [r for r in self.task_ledger.all_records()
                if r.get("state") not in ("cancelled", "completed",
                                          "failed")]
        self.assertEqual(live, [])

    def test_irreversible_step_can_never_be_preapproved(self):
        steps = [{"tool": "send_email", "args": {"to": "x@y.z"},
                  "label": "send mail"}]
        result = sa.create_away_job(
            "away-3", "Mail job", steps, pre_approved=[0],
            ledger=self.task_ledger, known_tools=self.known)
        self.assertFalse(result["ok"])
        self.assertIn("never be pre-approved", result["reason"])

    def test_overlapping_targets_queue_behind_the_first(self):
        first = sa.create_away_job(
            "away-a", "First", self._read_steps(), targets=["Downloads"],
            ledger=self.task_ledger, known_tools=self.known)
        self.assertTrue(first["ok"], first)
        second = sa.create_away_job(
            "away-b", "Second", self._read_steps(), targets=["Downloads"],
            ledger=self.task_ledger, known_tools=self.known)
        self.assertTrue(second["ok"], second)
        self.assertEqual(second["queued_after"], "away-a")


class TestAwayReport(_AwayCase):
    def test_coverage_check_refuses_an_incomplete_report(self):
        steps = self._read_steps()
        results = [{"step": 0, "tool": "read_file", "status": "success"}]
        with self.assertRaises(ValueError):
            sa.build_away_report_for_steps(
                "away-1", steps, results, status="done",
                started_at="2026-12-05T10:00:00",
                finished_at="2026-12-05T10:00:01")

    def test_unknown_status_is_never_done(self):
        steps = self._read_steps()
        results = [{"step": 0, "tool": "read_file", "status": "success"},
                   {"step": 1, "tool": "get_system_info", "status": "weird"}]
        report = sa.build_away_report_for_steps(
            "away-1", steps, results, status="partial",
            started_at="2026-12-05T10:00:00",
            finished_at="2026-12-05T10:00:01")
        self.assertEqual(len(report["did"]), 1)
        self.assertEqual(len(report["couldnt"]), 1)
        self.assertEqual(report["couldnt"][0]["kind"], "unknown")
        self.assertIn("interrupted before the outcome landed",
                      report["couldnt"][0]["reason"])

    def test_saved_report_and_spoken_report_agree(self):
        steps = self._read_steps()
        results = [{"step": 0, "tool": "read_file", "status": "success",
                    "verified_how": "funnel success"},
                   {"step": 1, "tool": "get_system_info", "status": "failed",
                    "reason": "funnel refused the step"}]
        report = sa.build_away_report_for_steps(
            "away-1", steps, results, status="partial",
            started_at="2026-12-05T10:00:00",
            finished_at="2026-12-05T10:00:05",
            ledger_task_id="task-1")
        ok, path = sa.save_away_report(report)
        self.assertTrue(ok, path)
        back, err = sa.load_away_report("away-1")
        self.assertIsNone(err)
        self.assertEqual(back, report)
        spoken = sa.away_report_speech(back)
        # The spoken text is generated from the saved record: it
        # names the done step and the failed step's reason.
        self.assertIn("read a.txt", spoken)
        self.assertIn("funnel refused the step", spoken)
        self.assertIn("partial", spoken)

    def test_refused_run_gets_a_report_too(self):
        report = sa.away_missed_report(
            "away-9", "2026-12-05T03:00:00",
            "scheduled start passed while the PC was off",
            steps=self._read_steps())
        self.assertEqual(report["status"], "missed")
        self.assertEqual(report["did"], [])
        self.assertEqual(len(report["skipped"]), 2)
        self.assertIn("missed", sa.away_report_speech(report))


class TestRunAwayJob(_AwayCase):
    def _registry(self):
        return _FakeRegistry({
            "read_file": lambda a: {"status": "success"},
            "get_system_info": lambda a: {"status": "success"},
            "send_email": lambda a: {"status": "success"},
        })

    def test_read_only_job_runs_and_reports_done(self):
        created = sa.create_away_job(
            "away-1", "Read job", self._read_steps(),
            ledger=self.task_ledger, known_tools=self.known)
        self.assertTrue(created["ok"], created)
        manifest, _ = sa.get_manifest("away-1")
        registry = self._registry()
        result = sa.run_job({"job_id": "away-1", "kind": "away"},
                            registry=registry)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status"], "done")
        self.assertEqual(len(result["report"]["did"]), 2)
        self.assertEqual(len(registry.calls), 2)
        back, err = sa.load_away_report("away-1")
        self.assertIsNone(err)
        self.assertEqual(back["status"], "done")

    def test_gated_step_without_preapproval_pauses_with_needs_you(self):
        steps = [{"tool": "read_file", "args": {"path": "a.txt"},
                  "label": "read a.txt"},
                 {"tool": "send_email", "args": {"to": "x@y.z"},
                  "label": "send the list"}]
        created = sa.create_away_job(
            "away-2", "Mail job", steps,
            ledger=self.task_ledger, known_tools=self.known)
        self.assertTrue(created["ok"], created)
        registry = self._registry()
        result = sa.run_job({"job_id": "away-2", "kind": "away"},
                            registry=registry)
        self.assertEqual(result["status"], "partial")
        # The send never ran: only the read dispatched.
        self.assertEqual([c[0] for c in registry.calls], ["read_file"])
        self.assertEqual(len(result["report"]["needs_you"]), 1)
        self.assertEqual(result["report"]["needs_you"][0]["step"], 1)

    def test_no_manifest_is_a_refused_run_with_a_report(self):
        result = sa.run_job({"job_id": "away-nope", "kind": "away"},
                            registry=self._registry())
        self.assertFalse(result["ok"])
        self.assertIn("no manifest", result["reason"])

    def test_queued_job_waits_for_the_first_reports(self):
        sa.create_away_job(
            "away-a", "First", self._read_steps(), targets=["Downloads"],
            ledger=self.task_ledger, known_tools=self.known)
        sa.create_away_job(
            "away-b", "Second", self._read_steps(), targets=["Downloads"],
            ledger=self.task_ledger, known_tools=self.known)
        result = sa.run_job({"job_id": "away-b", "kind": "away"},
                            registry=self._registry())
        self.assertEqual(result.get("status"), "queued")
        self.assertFalse(result["ok"])


class TestAwayResumeGate(_AwayCase):
    def test_effectful_remainder_waits_for_the_owner(self):
        record = {"state": "interrupted",
                  "steps": [{"tool": "read_file", "args": {}},
                            {"tool": "send_email", "args": {}}],
                  "outcomes": [{"status": "success"}]}
        gate = sa.away_resume_gate(record)
        self.assertEqual(gate["decision"], "wait_owner")
        self.assertEqual(len(gate["remaining"]), 1)

    def test_pure_reads_remainder_may_only_complete_the_report(self):
        record = {"state": "interrupted",
                  "steps": [{"tool": "read_file", "args": {}},
                            {"tool": "get_system_info", "args": {}}],
                  "outcomes": [{"status": "success"}]}
        gate = sa.away_resume_gate(record)
        self.assertEqual(gate["decision"], "reads_only")

    def test_non_interrupted_job_is_not_gated(self):
        gate = sa.away_resume_gate({"state": "completed", "steps": []})
        self.assertEqual(gate["decision"], "not_interrupted")


class TestAwayStartupOffer(_AwayCase):
    def test_completed_report_becomes_a_startup_offer(self):
        from gui import pending_recovery as pr
        steps = self._read_steps()
        results = [{"step": 0, "tool": "read_file", "status": "success"},
                   {"step": 1, "tool": "get_system_info", "status": "success"}]
        report = sa.build_away_report_for_steps(
            "away-1", steps, results, status="done",
            started_at="2026-12-05T10:00:00",
            finished_at="2026-12-05T10:00:05")
        ok, _path = sa.save_away_report(report)
        self.assertTrue(ok)
        offers = pr.startup_away_report_offers(data_dir=self.data_dir)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["kind"], "away_report")
        self.assertIn("While you were away", offers[0]["line"])
        self.assertIn("read a.txt", offers[0]["line"])


if __name__ == "__main__":
    unittest.main()
