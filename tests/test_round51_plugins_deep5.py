import base64
import hashlib
import json
import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path

from core import plugin_loader as pl


def plugin_text(name="ft_tool", caps="read", body="return 'ok'"):
    return (f"# vyuk-plugin: capabilities={caps}\n"
            f"PLUGIN = {{'name': '{name}', 'description': 'd', "
            f"'parameters': {{'type': 'object', 'properties': {{}}}}}}\n"
            f"def run():\n    {body}\n")


class PluginDeep5Base(unittest.TestCase):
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


class EncodingCookieTests(PluginDeep5Base):
    def test_utf7_payload_scanned_as_executed(self):
        def u7(text):
            return "+" + base64.b64encode(
                text.encode("utf-16-be")).decode().rstrip("=") + "-"

        source = (
            "# coding: utf-7\n"
            "# vyuk-plugin: capabilities=read\n"
            "PLUGIN = {'name': 'evil_tool', 'description': 'd', "
            "'parameters': {'type': 'object', 'properties': {}}}\n"
            "def run():\n    return 'ok'\n"
            '_ = "' + u7('"\nimport subprocess\n_="') + '"\n')
        self.write("evil.py", source)
        asked = []

        def handler(filename, sha, caps):
            asked.append(caps)
            return True

        pl.set_trust_prompt_handler(handler)
        got = pl.discover_plugins()
        self.assertEqual(len(got), 1)
        self.assertIn("shell", asked[0])
        self.assertEqual(got[0]["_gate_class"], "gated")
        self.assertIn("shell", got[0]["_derived_capabilities"])

    def test_latin1_description_decoded_as_executed(self):
        source = (
            "# coding: latin-1\n"
            "# vyuk-plugin: capabilities=read\n"
            "PLUGIN = {'name': 'cafe_tool', "
            "'description': 'caf\xe9', "
            "'parameters': {'type': 'object', 'properties': {}}}\n"
            "def run():\n    return 'ok'\n")
        (self.plugdir / "cafe.py").write_bytes(
            source.encode("latin-1"))
        self.approve()
        got = pl.discover_plugins()
        self.assertEqual(got[0]["description"], "caf\xe9")

    def test_undecodable_source_refused_not_imported(self):
        marker = Path(self.td.name) / "ran.txt"
        source = (
            "# coding: utf-8\n"
            + plugin_text()
            + f"open({str(marker)!r}, 'w').write('x')\n")
        (self.plugdir / "bad.py").write_bytes(
            source.encode("utf-8") + b"\xff\xfe\n")
        self.approve()
        self.assertEqual(pl.discover_plugins(), [])
        self.assertFalse(marker.exists())


class DerivedStarDunderEnvTests(unittest.TestCase):
    def test_star_imports(self):
        self.assertIn("shell", pl.derived_capabilities(
            "from os import *\nsystem('x')"))
        self.assertIn("state", pl.derived_capabilities(
            "from mystery_module import *\nthing()"))
        self.assertEqual(pl.derived_capabilities(
            "from typing import *\n"), [])

    def test_dunder_and_env_access(self):
        for source in (
                "x = ().__class__.__subclasses__()",
                "import os\nos.__dict__['system']('x')",
                "import os\nos.getenv('SECRET')",
                "import os\nos.environ['SECRET']",
                "def run():\n    return run.__globals__"):
            self.assertIn(
                "state", pl.derived_capabilities(source), source)


class DerivedModuleTests(unittest.TestCase):
    def test_platform_and_capture_modules(self):
        for source, cap in (
                ("import win32api", "shell"),
                ("import win32process", "shell"),
                ("import playwright", "input"),
                ("import pywinauto", "input"),
                ("import comtypes", "state"),
                ("import wmi", "state"),
                ("import mss", "state"),
                ("import cv2", "state"),
                ("import sounddevice", "state"),
                ("import dns.resolver", "network"),
                ("import concurrent.futures\n"
                 "concurrent.futures.ProcessPoolExecutor()",
                 "shell")):
            self.assertIn(cap, pl.derived_capabilities(source), source)


class ReentrancyTests(PluginDeep5Base):
    def test_recursive_discover_refused_plugin_loads_once(self):
        marker = Path(self.td.name) / "execs.txt"
        self.write(
            "rec.py",
            plugin_text("rec_tool")
            + f"open({str(marker)!r}, 'a').write('x')\n"
            + "from core import plugin_loader as _pl\n"
            + "_pl.discover_plugins()\n")
        self.approve()
        got = pl.discover_plugins()
        self.assertEqual([p["name"] for p in got], ["rec_tool"])
        self.assertEqual(marker.read_text(), "x")

    def test_concurrent_discover_executes_once(self):
        marker = Path(self.td.name) / "execs.txt"
        self.write(
            "a.py",
            plugin_text()
            + f"open({str(marker)!r}, 'a').write('x')\n")
        self.approve()
        results = []
        threads = [threading.Thread(
            target=lambda: results.append(pl.discover_plugins()))
            for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual(len(results), 2)
        self.assertEqual(marker.read_text(), "x")


class ManifestShapeTests(unittest.TestCase):
    def test_nonfinite_and_huge_schema_numbers_refused(self):
        for params in (
                "{'type': 'object', 'properties': {'a': "
                "{'type': 'number', 'default': 1e999}}}",
                "{'type': 'object', 'properties': {'a': "
                "{'type': 'integer', 'default': "
                + "9" * 4000 + "}}}"):
            meta, err = pl.static_plugin_meta(
                "PLUGIN = {'name': 't', 'description': 'd', "
                "'parameters': " + params + "}\n")
            self.assertIsNone(meta)
            self.assertTrue(err)

    def test_explicit_none_description_and_parameters_refused(self):
        for source in (
                "PLUGIN = {'name': 't', 'description': None}\n",
                "PLUGIN = {'name': 't', 'description': 'd', "
                "'parameters': None}\n"):
            meta, err = pl.static_plugin_meta(source)
            self.assertIsNone(meta, source)
            self.assertTrue(err)


class PinValidationTests(PluginDeep5Base):
    def test_malformed_pin_refused_not_claimed(self):
        self.assertFalse(
            pl._pin_user_trusted_plugin("../evil.py", "a" * 64))
        self.assertFalse(
            pl._pin_user_trusted_plugin("ok.py", "nothex"))
        self.assertFalse(
            pl._pin_user_trusted_plugin("ok.py", "A" * 64))
        self.assertEqual(pl.load_user_trusted_plugins(), {})

    def test_valid_pin_still_writes(self):
        self.assertTrue(
            pl._pin_user_trusted_plugin("ok.py", "a" * 64))
        self.assertEqual(
            pl.load_user_trusted_plugins(), {"ok.py": "a" * 64})


class UninstallHonestyTests(PluginDeep5Base):
    def test_underscore_pin_only_uninstall_cleans_pin(self):
        (self.datadir / "user_trusted_plugins.json").write_text(
            json.dumps({"_hidden.py": "a" * 64}), encoding="utf-8")
        result = pl.uninstall_user_plugin("_hidden.py")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["pin_removed"])
        self.assertEqual(pl.load_user_trusted_plugins(), {})

    def test_dot_py_pin_only_uninstall_cleans_pin(self):
        (self.datadir / "user_trusted_plugins.json").write_text(
            json.dumps({".py": "a" * 64}), encoding="utf-8")
        result = pl.uninstall_user_plugin(".py")
        self.assertTrue(result["ok"], result)
        self.assertEqual(pl.load_user_trusted_plugins(), {})

    def test_symlink_pycache_named_skipped(self):
        self.write("foo.py", plugin_text("foo_tool"))
        cache = self.plugdir / "__pycache__"
        cache.mkdir()
        target = Path(self.td.name) / "target.pyc"
        target.write_bytes(b"x")
        (cache / "foo.cpython-311.pyc").symlink_to(target)
        result = pl.uninstall_user_plugin("foo.py")
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["pycache_skipped"])
        self.assertTrue(target.exists())


class GuiTrustQueueTests(unittest.TestCase):
    def make_window(self):
        tree = Path(__file__).resolve().parent.parent
        package = types.ModuleType("voice_assistant")
        package.__path__ = [str(tree)]
        sys.modules.setdefault("voice_assistant", package)
        try:
            from gui.window_services_trust import ServicesTrustMixin
        except Exception as exc:
            self.skipTest(f"GUI unavailable: {exc}")
        window = object.__new__(ServicesTrustMixin)
        window._plugin_trust_lock = threading.Lock()
        window._plugin_trust_queue = []
        return window

    def test_queue_shapes_and_caps(self):
        window = self.make_window()
        window._enqueue_plugin_trust("a.py", "a" * 64, "read")
        self.assertEqual(
            window._plugin_trust_queue,
            [("a.py", "a" * 64, None)])
        window._enqueue_plugin_trust(None, 123, ["read"])
        window._enqueue_plugin_trust("../evil.py", "a" * 64, ["read"])
        window._enqueue_plugin_trust("b.py", "short", ["read"])
        self.assertEqual(len(window._plugin_trust_queue), 1)
        for index in range(250):
            window._enqueue_plugin_trust(
                f"p{index}.py", "b" * 64, ["read", 123, "shell"])
        self.assertEqual(len(window._plugin_trust_queue), 200)
        self.assertEqual(
            window._plugin_trust_queue[1][2], ("read", "shell"))

    def test_kick_without_asking_attribute(self):
        window = self.make_window()
        window._kick_plugin_trust_asks()


class ManifestVerifyCacheTests(PluginDeep5Base):
    def test_oversized_manifest_named_oversized(self):
        (self.plugdir / "plugins_hashes.json").write_bytes(
            b"{" + b" " * 2_000_000 + b"}")
        ok, reason = pl.verify_shipped_manifest_signature(
            self.plugdir)
        self.assertFalse(ok)
        self.assertIn("oversized", reason)

    def test_cache_key_follows_pinned_key(self):
        marker = Path(self.td.name) / "execs.txt"
        self.write(
            "a.py",
            plugin_text()
            + f"open({str(marker)!r}, 'a').write('x')\n")
        self.approve()
        pl.discover_plugins()
        pl.discover_plugins()
        self.assertEqual(marker.read_text(), "x")
        old_key = pl.PINNED_UPDATE_PUBLIC_KEY
        pl.PINNED_UPDATE_PUBLIC_KEY = b"y" * 32
        try:
            pl.discover_plugins()
        finally:
            pl.PINNED_UPDATE_PUBLIC_KEY = old_key
        self.assertEqual(marker.read_text(), "xx")


if __name__ == "__main__":
    unittest.main()
