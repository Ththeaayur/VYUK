import pathlib
import tempfile
import unittest

from core import confirm_gate
from core import permission_grants as pg
from core.funnel.tools_registry import tools

ROOT = pathlib.Path(__file__).resolve().parent.parent


class _DataGuard:
    def _scan(self):
        found = {}
        for path in sorted((ROOT / "data").rglob("*")):
            if path.is_file():
                try:
                    found[path.relative_to(ROOT / "data")] = \
                        path.read_bytes()
                except OSError:
                    pass
        return found

    def __enter__(self):
        self._saved = self._scan()
        return self

    def __exit__(self, *exc):
        current = self._scan()
        for rel in current:
            if rel not in self._saved:
                try:
                    ((ROOT / "data") / rel).unlink()
                except OSError:
                    pass
        for rel, data in self._saved.items():
            path = (ROOT / "data") / rel
            try:
                if not path.exists() or path.read_bytes() != data:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(data)
            except OSError:
                pass
        return False


class Bug6WriteFileFolderScopeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bug6_")
        self._store = pathlib.Path(self._tmp.name) / "permission_grants.json"
        pg.set_path_override(self._store)
        self._allowed = pathlib.Path(self._tmp.name) / "allowed"
        self._allowed.mkdir()
        self._outside = pathlib.Path(self._tmp.name) / "outside"
        self._outside.mkdir()
        self.assertTrue(pg.set_permission_state(
            "files", "granted", via="settings"))
        self.assertTrue(pg.add_folder(str(self._allowed),
                                      via="settings"))
        self._guard = _DataGuard()
        self._guard.__enter__()

    def tearDown(self):
        self._guard.__exit__()
        pg.clear_path_override()
        self._tmp.cleanup()

    def test_out_of_scope_refusal_names_allowed_folders(self):
        calls = []
        confirm_gate.register_handler(lambda n, s: calls.append(n) or True)
        try:
            target = self._outside / "snake_game.py"
            result = tools.execute(
                "write_file",
                {"filepath": str(target), "content": "print('hi')"})
        finally:
            confirm_gate.clear_handler()
        self.assertEqual(result.get("kind"), "refused")
        self.assertEqual(result.get("permission_id"), "files")
        self.assertIn("outside the folders",
                      result.get("message", ""))
        self.assertIn("Settings", result.get("message", ""))
        allowed = pg.list_folders()
        self.assertIn(str(self._allowed), allowed)
        self.assertIn(str(self._allowed), result.get("message", ""))
        self.assertEqual(calls, [])
        self.assertFalse(target.exists())

    def test_retry_inside_allowed_folder_creates_file(self):
        confirm_gate.register_handler(lambda n, s: True)
        try:
            target = self._allowed / "snake_game.py"
            result = tools.execute(
                "write_file",
                {"filepath": str(target), "content": "print('hi')"})
        finally:
            confirm_gate.clear_handler()
        self.assertEqual(result.get("status"), "success")
        self.assertTrue(target.exists())
        self.assertEqual(target.read_text(encoding="utf-8"), "print('hi')")

    def test_write_file_description_names_allowed_folder_rule(self):
        description = tools._tools["write_file"]["description"]
        self.assertIn("allowed folder", description)


class Bug6FileControlCreateFileTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="bug6fc_")
        self._store = pathlib.Path(self._tmp.name) / "permission_grants.json"
        pg.set_path_override(self._store)
        self._allowed = pathlib.Path(self._tmp.name) / "allowed"
        self._allowed.mkdir()
        self._outside = pathlib.Path(self._tmp.name) / "outside"
        self._outside.mkdir()
        self.assertTrue(pg.set_permission_state(
            "files", "granted", via="settings"))
        self.assertTrue(pg.add_folder(str(self._allowed),
                                      via="settings"))
        self._guard = _DataGuard()
        self._guard.__enter__()

    def tearDown(self):
        self._guard.__exit__()
        pg.clear_path_override()
        self._tmp.cleanup()

    def test_create_file_action_registered(self):
        entry = tools._tools["file_control"]
        props = entry["parameters"]["properties"]
        self.assertIn("create_file", props["action"]["enum"])
        self.assertIn("content", props)
        self.assertIn("create a file", entry["description"])

    def test_handler_creates_file_with_content(self):
        from core.desktop import control_files
        from core import tool_outcome as outcome_mod
        target = self._allowed / "snake_game.py"
        out = control_files.file_control(
            "create_file", str(target), content="print('hi')")
        self.assertTrue(outcome_mod.is_outcome(out))
        self.assertTrue(out.verified)
        self.assertEqual(target.read_text(encoding="utf-8"), "print('hi')")

    def test_handler_refuses_existing_file(self):
        from core.desktop import control_files
        from core import tool_outcome as outcome_mod
        target = self._allowed / "existing.py"
        target.write_text("old", encoding="utf-8")
        out = control_files.file_control(
            "create_file", str(target), content="new")
        self.assertTrue(outcome_mod.is_outcome(out))
        self.assertFalse(out.verified)
        self.assertEqual(target.read_text(encoding="utf-8"), "old")

    def test_funnel_create_file_in_scope_succeeds(self):
        confirm_gate.register_handler(lambda n, s: True)
        try:
            target = self._allowed / "snake_game.py"
            result = tools.execute(
                "file_control",
                {"action": "create_file", "path": str(target),
                 "content": "print('hi')"})
        finally:
            confirm_gate.clear_handler()
        self.assertEqual(result.get("status"), "success")
        self.assertEqual(target.read_text(encoding="utf-8"), "print('hi')")

    def test_funnel_create_file_out_of_scope_refused(self):
        calls = []
        confirm_gate.register_handler(lambda n, s: calls.append(n) or True)
        try:
            target = self._outside / "snake_game.py"
            result = tools.execute(
                "file_control",
                {"action": "create_file", "path": str(target),
                 "content": "print('hi')"})
        finally:
            confirm_gate.clear_handler()
        self.assertEqual(result.get("kind"), "refused")
        self.assertEqual(result.get("permission_id"), "files")
        self.assertIn("outside the folders", result.get("message", ""))
        self.assertIn(str(self._allowed), result.get("message", ""))
        self.assertEqual(calls, [])
        self.assertFalse(target.exists())

    def test_funnel_create_file_protected_path_refused(self):
        target = self._allowed / ".env"
        result = tools.execute(
            "file_control",
            {"action": "create_file", "path": str(target),
             "content": "x=1"})
        self.assertEqual(result.get("kind"), "refused")
        self.assertIn("protected path", result.get("message", ""))
        self.assertFalse(target.exists())

    def test_funnel_create_file_install_tree_refused(self):
        self.assertTrue(pg.set_permission_state(
            "files", "unknown", via="settings"))
        target = ROOT / "core" / "planted_by_test.py"
        result = tools.execute(
            "file_control",
            {"action": "create_file", "path": str(target),
             "content": "x=1"})
        self.assertEqual(result.get("kind"), "refused")
        self.assertIn("program folder", result.get("message", ""))
        self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
