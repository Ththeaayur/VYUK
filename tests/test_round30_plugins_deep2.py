import json
import sys
import tempfile
import unittest
from pathlib import Path

from core import plugin_loader as pl


def plugin_text(name="ek_tool", caps="read", extra="", body="return 'ok'"):
    return (f"# vyuk-plugin: capabilities={caps}\n"
            f"PLUGIN = {{'name': '{name}', 'description': 'd', "
            f"'parameters': {{'type': 'object', 'properties': {{}}}}"
            f"{extra}}}\n"
            f"def run():\n    {body}\n")


class PluginDeep2Tests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        root = Path(self.td.name)
        self.plugdir = root / "plugins"
        self.datadir = root / "data"
        self.plugdir.mkdir()
        self.datadir.mkdir()
        (self.plugdir / "plugins_hashes.json").write_text(
            "{}", encoding="utf-8")
        self.old_plugins = pl.PLUGINS_DIR
        self.old_data = pl.DATA_DIR
        pl.PLUGINS_DIR = self.plugdir
        pl.DATA_DIR = self.datadir
        pl.clear_plugin_cache()
        pl.clear_trust_prompt_handler()

    def tearDown(self):
        pl.PLUGINS_DIR = self.old_plugins
        pl.DATA_DIR = self.old_data
        pl.clear_plugin_cache()
        pl.clear_trust_prompt_handler()
        for name in list(sys.modules):
            if name.startswith("vyuk_plugin."):
                sys.modules.pop(name, None)
        self.td.cleanup()

    def write(self, filename, text):
        (self.plugdir / filename).write_text(text, encoding="utf-8")

    def approve(self):
        pl.set_trust_prompt_handler(lambda *args: True)

    def test_handler_registered_after_refusal_prompts(self):
        self.write("a.py", plugin_text())
        self.assertEqual(pl.discover_plugins(), [])
        self.approve()
        self.assertEqual(
            [p["name"] for p in pl.discover_plugins()], ["ek_tool"])

    def test_same_size_update_loads_new_code(self):
        self.approve()
        self.write("a.py", plugin_text(body="return 'v1'"))
        first = pl.discover_plugins()
        self.assertEqual(first[0]["_handler"](), "v1")
        self.write("a.py", plugin_text(body="return 'v2'"))
        second = pl.discover_plugins()
        self.assertEqual(second[0]["_handler"](), "v2")

    def test_declaration_in_docstring_does_not_count(self):
        text = ('"""\n# vyuk-plugin: capabilities=read\n"""\n'
                + plugin_text().split("\n", 1)[1])
        self.assertIsNone(pl.parse_capabilities(text))

    def test_declaration_after_docstring_counts(self):
        text = '"""doc"""\n' + plugin_text()
        self.assertEqual(pl.parse_capabilities(text), ["read"])

    def test_duplicate_declarations_union(self):
        text = ("# vyuk-plugin: capabilities=read\n"
                "# vyuk-plugin: capabilities=shell\n")
        self.assertEqual(pl.parse_capabilities(text),
                         ["read", "shell"])

    def test_declaration_after_code_ignored(self):
        text = "x = 1\n# vyuk-plugin: capabilities=read\n"
        self.assertIsNone(pl.parse_capabilities(text))

    def test_derived_dynamic_and_library_caps(self):
        self.assertEqual(
            pl.derived_capabilities(
                "import os\ngetattr(os, 'system')('x')"), ["state"])
        self.assertEqual(
            pl.derived_capabilities("globals()"), ["state"])
        derived = pl.derived_capabilities(
            "import webbrowser, sqlite3, multiprocessing\n")
        self.assertEqual(derived, ["network", "shell", "write"])

    def test_uninstall_case_variant_of_shipped_refused(self):
        (self.plugdir / "plugins_hashes.json").write_text(
            json.dumps({"ship.py": "0" * 64}), encoding="utf-8")
        self.write("ship.py", plugin_text("ship_tool"))
        result = pl.uninstall_user_plugin("SHIP.py")
        self.assertFalse(result["ok"])
        self.assertTrue((self.plugdir / "ship.py").exists())

    def test_uninstall_removes_pycache_and_case_pin(self):
        self.approve()
        self.write("u.py", plugin_text())
        self.assertEqual(len(pl.discover_plugins()), 1)
        cache = self.plugdir / "__pycache__"
        cache.mkdir(exist_ok=True)
        (cache / "u.cpython-312.pyc").write_bytes(b"x")
        result = pl.uninstall_user_plugin("U.py")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["removed_pycache"], 1)
        self.assertFalse((cache / "u.cpython-312.pyc").exists())
        self.assertEqual(pl.load_user_trusted_plugins(), {})

    def test_uninstall_missing_is_honest_failure(self):
        result = pl.uninstall_user_plugin("ghost.py")
        self.assertFalse(result["ok"])

    def test_future_min_vyuk_refused_before_import(self):
        self.approve()
        self.write("v.py", plugin_text(extra=", 'min_vyuk': '99.0'"))
        self.assertEqual(pl.discover_plugins(), [])

    def test_malformed_version_refused(self):
        self.approve()
        self.write("v.py", plugin_text(extra=", 'version': 'banana'"))
        self.assertEqual(pl.discover_plugins(), [])

    def test_malformed_meta_refused(self):
        self.approve()
        self.write(
            "m.py",
            "# vyuk-plugin: capabilities=read\n"
            "PLUGIN = {'name': 'm_tool', 'description': 123, "
            "'parameters': 'junk'}\n"
            "def run():\n    return 1\n")
        self.assertEqual(pl.discover_plugins(), [])

    def test_huge_description_refused(self):
        self.approve()
        self.write(
            "big.py",
            "# vyuk-plugin: capabilities=read\n"
            "PLUGIN = {'name': 'big_tool', 'description': '"
            + "x" * 5000 + "'}\n"
            "def run():\n    return 1\n")
        self.assertEqual(pl.discover_plugins(), [])

    def test_required_must_be_declared_property(self):
        self.approve()
        self.write(
            "r.py",
            "# vyuk-plugin: capabilities=read\n"
            "PLUGIN = {'name': 'r_tool', 'description': 'd', "
            "'parameters': {'type': 'object', 'properties': {}, "
            "'required': ['nope']}}\n"
            "def run():\n    return 1\n")
        self.assertEqual(pl.discover_plugins(), [])

    def test_symlinked_plugin_refused(self):
        self.approve()
        outside = Path(self.td.name) / "outside.py"
        outside.write_text(plugin_text(), encoding="utf-8")
        (self.plugdir / "link.py").symlink_to(outside)
        self.assertEqual(pl.discover_plugins(), [])

    def test_case_duplicate_tool_names_collide(self):
        self.approve()
        self.write("a.py", plugin_text("MyTool"))
        self.write("b.py", plugin_text("mytool"))
        self.assertEqual(
            [p["name"] for p in pl.discover_plugins()], ["MyTool"])

    def test_cache_entries_are_copies(self):
        self.approve()
        self.write("a.py", plugin_text())
        pl.discover_plugins()
        first = pl.discover_plugins()
        first[0]["name"] = "mutated"
        first[0]["description"] = "hacked"
        second = pl.discover_plugins()
        self.assertEqual(second[0]["name"], "ek_tool")
        self.assertEqual(second[0]["description"], "d")

    def test_oversize_plugin_refused(self):
        self.approve()
        self.write("huge.py", plugin_text() + "#" + "x" * 1_100_000)
        self.assertEqual(pl.discover_plugins(), [])

    def test_async_run_refused(self):
        self.approve()
        self.write(
            "asy.py",
            "# vyuk-plugin: capabilities=read\n"
            "PLUGIN = {'name': 'asy_tool', 'description': 'd'}\n"
            "async def run():\n    return 1\n")
        self.assertEqual(pl.discover_plugins(), [])
        self.assertNotIn("vyuk_plugin.asy", sys.modules)

    def test_regenerate_skips_symlinks(self):
        outside = Path(self.td.name) / "outside.py"
        outside.write_text(plugin_text(), encoding="utf-8")
        (self.plugdir / "link.py").symlink_to(outside)
        self.write("real.py", plugin_text("real_tool"))
        manifest = pl.regenerate_hash_manifest(self.plugdir)
        self.assertIn("real.py", manifest)
        self.assertNotIn("link.py", manifest)

    def test_honest_plugin_still_loads(self):
        self.approve()
        self.write("a.py", plugin_text())
        got = pl.discover_plugins()
        self.assertEqual([p["name"] for p in got], ["ek_tool"])
        self.assertEqual(got[0]["_gate_class"], "read")
        self.assertEqual(got[0]["_handler"](), "ok")


if __name__ == "__main__":
    unittest.main()
