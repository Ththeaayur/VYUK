"""Phase 17.2 — driving a brand-new app (build plan §2).

Headless tests for the adapter-registry additions
(core/desktop/app_adapters.py: shortcuts, register_explored,
note_adapter_session, strike_adapter, explored persistence,
explore_app) and the explore_app voice tool
(core/phase17_tools.py).

Every test injects fakes, so nothing here reads a real window,
clicks anything, or touches the network. The production readers
/ probe run only on Windows — covered by the field check in the
plan (§10, Proofs 2A–2D), never by this suite.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from core.desktop import app_adapters as aa  # noqa: E402
from core import phase17_tools  # noqa: E402

_FOREGROUND = {"proc": "notepad.exe",
               "window_class": "Notepad",
               "title": "Untitled - Notepad"}


def _marks(*names):
    return [{"id": i + 1, "name": name, "control_type": "Button",
             "rect": (10 * i, 10, 10 * i + 80, 40), "source": "uia"}
            for i, name in enumerate(names)]


def _vocab(*phrases):
    return {phrase: {"kind": "action", "name": phrase}
            for phrase in phrases}


def _restore_shipped_adapters():
    """Re-register the three shipped adapters after a reset.

    The shipped adapters register at tools_registry import
    (startup); reset_registry() empties the registry, so a suite
    that resets must put them back — otherwise a later suite in
    the same pytest process finds an empty registry, a state
    that never exists in production (reset_registry is
    tests-only). These are the exact startup calls (register +
    the G2 terms read), so the restored state is the startup
    state, not a test double. Called from every tearDown below.
    """
    from core.desktop.chrome_adapter import register_chrome_adapter
    from core.desktop.explorer_adapter import register_explorer_adapter
    from core.desktop.vscode_adapter import register_vscode_adapter

    register_chrome_adapter()
    register_explorer_adapter()
    register_vscode_adapter()


class ShortcutsTestCase(unittest.TestCase):
    def setUp(self):
        aa.reset_registry()

    def tearDown(self):
        aa.reset_registry()
        _restore_shipped_adapters()

    def test_shortcut_for_known_action(self):
        aa.register({
            "app_id": "demo", "identity_signatures": [{"proc": "demo.exe"}],
            "vocabulary": {"new tab": {"kind": "menu", "path": ["New tab"]}},
            "safe_actions": ["menu:New tab"], "confirm_actions": [],
            "shortcuts": {"menu:New tab": ["ctrl+t"]},
            "adapter_version": "1.0", "verified_app_versions": []})
        self.assertEqual(aa.shortcut_for("demo", "menu:New tab"),
                         ["ctrl+t"])
        self.assertIsNone(aa.shortcut_for("demo", "menu:New window"))
        self.assertIsNone(aa.shortcut_for("missing", "menu:New tab"))

    def test_shortcut_for_undeclared_action_refuses_registration(self):
        result = aa.register({
            "app_id": "demo", "identity_signatures": [{"proc": "demo.exe"}],
            "vocabulary": {"new tab": {"kind": "menu", "path": ["New tab"]}},
            "safe_actions": ["menu:New tab"], "confirm_actions": [],
            "shortcuts": {"menu:New window": ["ctrl+n"]},
            "adapter_version": "1.0", "verified_app_versions": []})
        self.assertFalse(result["ok"])
        self.assertIn("undeclared", result["refusal"]["reason"])

    def test_chord_shortcut_is_a_list_of_presses(self):
        aa.register({
            "app_id": "demo", "identity_signatures": [{"proc": "demo.exe"}],
            "vocabulary": {"open folder": {"kind": "menu",
                                           "path": ["File", "Open Folder..."]}},
            "safe_actions": ["menu:File → Open Folder..."],
            "confirm_actions": [],
            "shortcuts": {"menu:File → Open Folder...":
                          ["ctrl+k", "ctrl+o"]},
            "adapter_version": "1.0", "verified_app_versions": []})
        self.assertEqual(
            aa.shortcut_for("demo", "menu:File → Open Folder..."),
            ["ctrl+k", "ctrl+o"])

    def test_shipped_adapters_carry_shortcuts(self):
        # The three hand-written adapters register at tools_registry
        # import; their record builders carry shortcuts.
        from core.desktop.chrome_adapter import chrome_adapter_record
        from core.desktop.explorer_adapter import explorer_adapter_record
        from core.desktop.vscode_adapter import vscode_adapter_record

        chrome = chrome_adapter_record()
        self.assertEqual(chrome["shortcuts"]["menu:New tab"], ["ctrl+t"])
        self.assertEqual(chrome["shortcuts"]["action:close tab"],
                         ["ctrl+w"])
        self.assertNotIn("menu:Settings", chrome["shortcuts"])
        explorer = explorer_adapter_record()
        self.assertEqual(explorer["shortcuts"]["menu:Rename"], ["f2"])
        self.assertEqual(explorer["shortcuts"]["action:go up"],
                         ["alt+up"])
        vscode = vscode_adapter_record()
        self.assertEqual(
            vscode["shortcuts"]["menu:File → Open Folder..."],
            ["ctrl+k", "ctrl+o"])
        self.assertEqual(vscode["shortcuts"]["menu:Edit → Undo"],
                         ["ctrl+z"])


class RegisterExploredTestCase(unittest.TestCase):
    def setUp(self):
        aa.reset_registry()

    def tearDown(self):
        aa.reset_registry()
        _restore_shipped_adapters()

    def _register(self, **overrides):
        record = {"app_id": "notepad",
                  "identity_signatures": [{"proc": "notepad.exe"}],
                  "vocabulary": _vocab("new file"),
                  "safe_actions": ["action:new file"],
                  "confirm_actions": []}
        record.update(overrides)
        return aa.register_explored(**record)

    def test_explored_markers(self):
        result = self._register(app_version="11.0")
        self.assertTrue(result["ok"])
        record = aa.get_adapter("notepad")
        self.assertEqual(record["adapter_version"], "explored-1")
        self.assertEqual(record["terms_status"], "unread")
        self.assertTrue(record["explored"])
        self.assertEqual(record["verified_sessions"], 0)
        self.assertFalse(record["graduated"])
        self.assertEqual(record["verified_app_versions"], ["11.0"])

    def test_duplicate_refuses(self):
        self.assertTrue(self._register()["ok"])
        result = self._register()
        self.assertFalse(result["ok"])
        self.assertEqual(result["refusal"]["code"], "duplicate-adapter")

    def test_invalid_record_stores_nothing(self):
        result = self._register(vocabulary={})
        self.assertFalse(result["ok"])
        self.assertIsNone(aa.get_adapter("notepad"))

    def test_terms_gate_applies_to_explored(self):
        self.assertTrue(self._register()["ok"])
        self.assertFalse(aa.shippability("notepad")["shippable"])
        self.assertIn("terms unread",
                      aa.shippability("notepad")["reason"])


class SessionAndStrikeTestCase(unittest.TestCase):
    def setUp(self):
        aa.reset_registry()
        aa.register_explored(
            app_id="notepad",
            identity_signatures=[{"proc": "notepad.exe"}],
            vocabulary=_vocab("new file"),
            safe_actions=["action:new file"], confirm_actions=[],
            app_version="11.0")

    def tearDown(self):
        aa.reset_registry()
        _restore_shipped_adapters()

    def test_graduation_at_two_verified_sessions(self):
        first = aa.note_adapter_session("notepad", True)
        self.assertEqual(first["verified_sessions"], 1)
        self.assertFalse(first["graduated"])
        second = aa.note_adapter_session("notepad", True)
        self.assertEqual(second["verified_sessions"], 2)
        self.assertTrue(second["graduated"])
        self.assertTrue(aa.get_adapter("notepad")["graduated"])

    def test_failure_drops_back_to_unproven(self):
        aa.note_adapter_session("notepad", True)
        aa.note_adapter_session("notepad", True)
        self.assertTrue(aa.get_adapter("notepad")["graduated"])
        failed = aa.note_adapter_session(
            "notepad", False, reason="control vanished")
        self.assertEqual(failed["verified_sessions"], 0)
        self.assertFalse(failed["graduated"])

    def test_session_for_hand_written_adapter_refuses(self):
        aa.register({
            "app_id": "demo", "identity_signatures": [{"proc": "demo.exe"}],
            "vocabulary": {"new tab": {"kind": "menu", "path": ["New tab"]}},
            "safe_actions": ["menu:New tab"], "confirm_actions": [],
            "adapter_version": "1.0", "verified_app_versions": []})
        result = aa.note_adapter_session("demo", True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["refusal"]["code"], "not-explored")

    def test_strike_never_reproves_on_same_evidence(self):
        struck = aa.strike_adapter("notepad", "definitive failure")
        self.assertTrue(struck["ok"])
        self.assertTrue(struck["was_registered"])
        self.assertIsNone(aa.get_adapter("notepad"))
        self.assertEqual(aa.struck_adapters(), ["notepad"])
        same = aa.register_explored(
            app_id="notepad",
            identity_signatures=[{"proc": "notepad.exe"}],
            vocabulary=_vocab("new file"),
            safe_actions=["action:new file"], confirm_actions=[],
            app_version="11.0")
        self.assertFalse(same["ok"])
        self.assertEqual(same["refusal"]["code"], "struck-adapter")
        # A new version is new evidence — exploration may resume.
        newer = aa.register_explored(
            app_id="notepad",
            identity_signatures=[{"proc": "notepad.exe"}],
            vocabulary=_vocab("new file"),
            safe_actions=["action:new file"], confirm_actions=[],
            app_version="12.0")
        self.assertTrue(newer["ok"])

    def test_strike_needs_a_reason(self):
        result = aa.strike_adapter("notepad", "")
        self.assertFalse(result["ok"])
        self.assertIsNotNone(aa.get_adapter("notepad"))


class PersistenceTestCase(unittest.TestCase):
    def setUp(self):
        aa.reset_registry()
        self._tmp = tempfile.TemporaryDirectory()
        self._path = Path(self._tmp.name) / "explored_adapters.json"

    def tearDown(self):
        aa.reset_registry()
        _restore_shipped_adapters()
        self._tmp.cleanup()

    def _register_one(self):
        aa.register_explored(
            app_id="notepad",
            identity_signatures=[{"proc": "notepad.exe"}],
            vocabulary=_vocab("new file"),
            safe_actions=["action:new file"], confirm_actions=[],
            app_version="11.0")
        aa.note_adapter_session("notepad", True)

    def test_round_trip_remembers_map_sessions_and_strike(self):
        self._register_one()
        aa.strike_adapter("other", "never explored here")
        aa.load_explored_adapters(self._path)  # sets the path
        saved = aa.save_explored_adapters()
        self.assertTrue(saved["ok"])
        aa.reset_registry()
        notes, count = aa.load_explored_adapters(self._path)
        self.assertEqual(count, 1)
        record = aa.get_adapter("notepad")
        self.assertIsNotNone(record)
        self.assertEqual(record["verified_sessions"], 1)
        self.assertEqual(record["adapter_version"], "explored-1")
        self.assertEqual(aa.struck_adapters(), ["other"])

    def test_corrupt_file_loads_empty_and_is_left_untouched(self):
        self._path.write_text("{not json", encoding="utf-8")
        notes, count = aa.load_explored_adapters(self._path)
        self.assertEqual(count, 0)
        self.assertTrue(any("unreadable" in note for note in notes))
        self.assertEqual(self._path.read_text(encoding="utf-8"),
                         "{not json")
        self.assertEqual(aa.list_adapters(), [])

    def test_missing_file_loads_empty(self):
        notes, count = aa.load_explored_adapters(self._path)
        self.assertEqual(count, 0)
        self.assertTrue(any("no persisted" in note for note in notes))


class ExploreAppTestCase(unittest.TestCase):
    def setUp(self):
        aa.reset_registry()

    def tearDown(self):
        aa.reset_registry()
        _restore_shipped_adapters()

    def _explore(self, task, marks, probe, **kwargs):
        return aa.explore_app(
            dict(_FOREGROUND), task,
            read_tree=lambda _fg: "Notepad\n  New (Button)\n",
            read_marks=lambda _fg: list(marks),
            probe=probe, **kwargs)

    def test_known_app_short_circuits(self):
        aa.register_explored(
            app_id="notepad",
            identity_signatures=[{"proc": "notepad.exe"}],
            vocabulary=_vocab("new file"),
            safe_actions=["action:new file"], confirm_actions=[])
        result = self._explore(
            "open a new file", _marks("New"),
            probe=lambda _name: (_ for _ in ()).throw(
                AssertionError("no probe should run for a known app")))
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "known")
        self.assertEqual(result["adapter_id"], "notepad")

    def test_task_relevant_control_probed_and_mapped(self):
        calls = []

        def probe(name):
            calls.append(name)
            return {"clicked": True, "verified": True,
                    "detail": "effect verified"}

        result = self._explore("open a new file",
                               _marks("New", "Save", "Help"), probe)
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "explored")
        self.assertEqual(result["app_id"], "notepad")
        self.assertEqual(calls, ["New"])  # only the task's control
        self.assertEqual(result["vocabulary"], ["new"])
        self.assertEqual(result["verified_sessions"], 1)
        self.assertFalse(result["graduated"])
        record = aa.get_adapter("notepad")
        self.assertIsNotNone(record)
        self.assertEqual(record["adapter_version"], "explored-1")
        self.assertEqual(record["terms_status"], "unread")
        self.assertIn("new", record["vocabulary"])
        self.assertIn("haven't used notepad.exe before",
                      result["announcement"].lower())

    def test_unverified_probe_is_not_knowledge(self):
        def probe(_name):
            return {"clicked": True, "verified": False,
                    "detail": "no effect observed"}

        result = self._explore("open a new file",
                               _marks("New"), probe)
        self.assertFalse(result["ok"])
        self.assertIsNone(aa.get_adapter("notepad"))
        self.assertIn("no control verified by effect", result["reason"])

    def test_destructive_control_is_never_probed(self):
        calls = []

        def probe(name):
            calls.append(name)
            return {"clicked": True, "verified": True, "detail": "ok"}

        result = self._explore("delete the file and start a new one",
                               _marks("Delete All", "New"), probe)
        self.assertEqual(calls, ["New"])
        self.assertNotIn("delete all", result["vocabulary"])

    def test_vision_fallback_when_marks_under_three(self):
        calls = []

        def probe(name):
            calls.append(name)
            return {"clicked": True, "verified": True, "detail": "ok"}

        def describe(_image_bytes, _question, **_kwargs):
            return {"ok": True,
                    "text": 'A toolbar at the top with "New" and "Open".',
                    "rung": "local-vlm", "grounded": True,
                    "timings": {}}

        result = self._explore(
            "open a new file", _marks("New"), probe,
            describe_image_fn=describe, capture_fn=lambda: b"fake-jpeg")
        self.assertTrue(result["ok"])
        self.assertTrue(result["map"]["vision_fallback"])
        self.assertIn("New", [entry["name"] for entry in result["probes"]
                              if entry["provenance"] == "uia"
                              or entry["provenance"] == "vision"])
        record = aa.get_adapter("notepad")
        self.assertIsNotNone(record)

    def test_no_task_relevant_controls_fails_honestly(self):
        result = self._explore(
            "export the spreadsheet",
            _marks("New", "Save"),
            probe=lambda _name: {"clicked": True, "verified": True,
                                 "detail": "ok"})
        self.assertFalse(result["ok"])
        self.assertIsNone(aa.get_adapter("notepad"))

    def test_no_foreground_identity_refuses(self):
        result = aa.explore_app({}, "open a new file")
        self.assertFalse(result["ok"])
        self.assertIn("foreground", result["reason"])

    def test_explore_never_raises(self):
        result = aa.explore_app(
            dict(_FOREGROUND), "open a new file",
            read_tree=lambda _fg: (_ for _ in ()).throw(
                RuntimeError("tree exploded")),
            read_marks=lambda _fg: (_ for _ in ()).throw(
                RuntimeError("marks exploded")),
            probe=lambda _name: (_ for _ in ()).throw(
                RuntimeError("probe exploded")))
        self.assertFalse(result["ok"])


class ExploreToolTestCase(unittest.TestCase):
    def setUp(self):
        aa.reset_registry()
        self._saved = dict(phase17_tools._PHASE17_INJECT)
        phase17_tools._PHASE17_INJECT["explore"] = {
            "foreground_fn": lambda: dict(_FOREGROUND),
            "explore_fn": lambda fg, task: {
                "ok": True, "mode": "explored", "adapter_id": "notepad",
                "app_id": "notepad", "vocabulary": ["new"],
                "verified_sessions": 1, "graduated": False,
                "probes": [], "announcement": "mapped notepad"},
        }

    def tearDown(self):
        aa.reset_registry()
        _restore_shipped_adapters()
        phase17_tools._PHASE17_INJECT.clear()
        phase17_tools._PHASE17_INJECT.update(self._saved)

    def test_handler_reports_the_map(self):
        result = json.loads(
            phase17_tools.explore_app_handler("open a new file"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["mode"], "explored")
        self.assertEqual(result["vocabulary"], ["new"])
        self.assertIn("mapped notepad", result["message"])

    def test_handler_refuses_app_mismatch(self):
        result = json.loads(
            phase17_tools.explore_app_handler("open a new file",
                                              app="word"))
        self.assertFalse(result["ok"])
        self.assertIn("notepad", result["message"])

    def test_handler_needs_a_task(self):
        result = json.loads(phase17_tools.explore_app_handler(""))
        self.assertFalse(result["ok"])


if __name__ == "__main__":
    unittest.main()
