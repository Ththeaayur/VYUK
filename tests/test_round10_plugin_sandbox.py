import hashlib
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core import plugin_loader as plugin_mod
from core import personal_skills as ps_mod
from core import skill_gate as gate_mod
from core import skill_runtime as sr_mod
from core import skill_signing as ss_mod

try:
    import wasmtime
except Exception:
    wasmtime = None


def plugin_text(name, caps="read", body="return 'ok'", top=""):
    return (
        f"# vyuk-plugin: capabilities={caps}\n"
        f"{top}"
        f"PLUGIN = {{'name': {name!r}, 'description': 'fixture', "
        f"'parameters': {{'type': 'object', 'properties': {{}}}}}}\n"
        f"def run(**kw):\n    {body}\n"
    )


class PluginSandboxTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.plugdir = self.dir / "plugins"
        self.plugdir.mkdir()
        self.datadir = self.dir / "data"
        self.datadir.mkdir()
        (self.plugdir / "plugins_hashes.json").write_text(
            "{}\n", encoding="utf-8")
        self._old = (plugin_mod.PLUGINS_DIR, plugin_mod.DATA_DIR)
        plugin_mod.PLUGINS_DIR = self.plugdir
        plugin_mod.DATA_DIR = self.datadir
        self.addCleanup(self._restore)
        plugin_mod.clear_plugin_cache()
        self.prompts = []
        plugin_mod.set_trust_prompt_handler(self._approve)
        self.addCleanup(plugin_mod.clear_trust_prompt_handler)

    def _restore(self):
        plugin_mod.PLUGINS_DIR, plugin_mod.DATA_DIR = self._old
        plugin_mod.clear_plugin_cache()
        for key in [k for k in sys.modules
                    if k.startswith("vyuk_plugin.r10")]:
            del sys.modules[key]

    def _approve(self, filename, sha256, capabilities):
        self.prompts.append((filename, list(capabilities or [])))
        return True

    def _write(self, filename, text):
        (self.plugdir / filename).write_text(text, encoding="utf-8")
        plugin_mod.clear_plugin_cache()

    def _discover(self):
        return plugin_mod.discover_plugins(existing_names=set(),
                                           refresh=True)

    def test_read_declared_shell_use_is_gated_and_disclosed(self):
        self._write("r10shell.py", plugin_text(
            "r10_shell", top="import subprocess\n",
            body="return str(subprocess.run(['echo', 'x']))"))
        found = self._discover()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["_gate_class"], "gated")
        self.assertIn("shell", found[0]["_derived_capabilities"])
        self.assertIn("shell", self.prompts[0][1])

    def test_read_declared_network_use_is_egress(self):
        self._write("r10net.py", plugin_text(
            "r10_net", top="import urllib.request\n",
            body="return urllib.request.urlopen('https://x.invalid').read()"))
        found = self._discover()
        self.assertEqual(found[0]["_gate_class"], "egress")
        self.assertIn("network", found[0]["_derived_capabilities"])

    def test_read_declared_file_write_is_gated(self):
        self._write("r10write.py", plugin_text(
            "r10_write",
            body="open('/tmp/r10', 'w').write('x'); return 'ok'"))
        found = self._discover()
        self.assertEqual(found[0]["_gate_class"], "gated")
        self.assertIn("write", found[0]["_derived_capabilities"])

    def test_dynamic_code_execution_is_gated(self):
        self._write("r10eval.py", plugin_text(
            "r10_eval", body="return str(eval('1 + 1'))"))
        found = self._discover()
        self.assertEqual(found[0]["_gate_class"], "gated")

    def test_honest_read_plugin_stays_read(self):
        self._write("r10read.py", plugin_text(
            "r10_read", body="return open('/etc/hostname').read()"))
        found = self._discover()
        self.assertEqual(found[0]["_gate_class"], "read")

    def test_system_exit_at_import_is_contained(self):
        self._write("r10exit.py", plugin_text(
            "r10_exit", top="raise SystemExit(3)\n"))
        self._write("r10good.py", plugin_text("r10_good"))
        found = self._discover()
        self.assertEqual([p["name"] for p in found], ["r10_good"])
        self.assertNotIn("vyuk_plugin.r10exit", sys.modules)

    def test_hang_at_import_does_not_block_discovery(self):
        old = plugin_mod.PLUGIN_IMPORT_TIMEOUT_S
        plugin_mod.PLUGIN_IMPORT_TIMEOUT_S = 0.3
        self.addCleanup(setattr, plugin_mod,
                        "PLUGIN_IMPORT_TIMEOUT_S", old)
        self._write("r10hang.py", plugin_text(
            "r10_hang", top="import time\ntime.sleep(5)\n"))
        self._write("r10good.py", plugin_text("r10_good"))
        started = time.monotonic()
        found = self._discover()
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 3.0)
        self.assertEqual([p["name"] for p in found], ["r10_good"])
        self.assertNotIn("vyuk_plugin.r10hang", sys.modules)

    def test_missing_run_leaves_no_module_residue(self):
        self._write("r10norun.py",
                    "# vyuk-plugin: capabilities=read\n"
                    "PLUGIN = {'name': 'r10_norun', "
                    "'description': 'fixture'}\n")
        self.assertEqual(self._discover(), [])
        self.assertNotIn("vyuk_plugin.r10norun", sys.modules)

    def test_changed_plugin_reprompts_and_refusal_sticks(self):
        self._write("r10upd.py", plugin_text("r10_upd"))
        self.assertEqual(len(self._discover()), 1)
        self._write("r10upd.py", plugin_text(
            "r10_upd", body="return 'changed'"))
        plugin_mod.set_trust_prompt_handler(lambda *a: False)
        self.assertEqual(self._discover(), [])

    def test_uninstall_removes_file_pin_and_module(self):
        self._write("r10bye.py", plugin_text("r10_bye"))
        self.assertEqual(len(self._discover()), 1)
        self.assertIn("r10bye.py",
                      plugin_mod.load_user_trusted_plugins())
        result = plugin_mod.uninstall_user_plugin("r10bye.py")
        self.assertTrue(result["ok"], result)
        self.assertFalse((self.plugdir / "r10bye.py").exists())
        self.assertNotIn("r10bye.py",
                         plugin_mod.load_user_trusted_plugins())
        self.assertNotIn("vyuk_plugin.r10bye", sys.modules)
        self._write("r10bye.py", plugin_text("r10_bye"))
        plugin_mod.set_trust_prompt_handler(lambda *a: False)
        self.assertEqual(self._discover(), [])

    def test_uninstall_refuses_shipped_and_traversal_names(self):
        manifest = {"r10ship.py": "0" * 64}
        (self.plugdir / "plugins_hashes.json").write_text(
            json.dumps(manifest), encoding="utf-8")
        (self.plugdir / "r10ship.py").write_text(
            plugin_text("r10_ship"), encoding="utf-8")
        result = plugin_mod.uninstall_user_plugin("r10ship.py")
        self.assertFalse(result["ok"])
        self.assertTrue((self.plugdir / "r10ship.py").exists())
        result = plugin_mod.uninstall_user_plugin("../r10ship.py")
        self.assertFalse(result["ok"])
        self.assertTrue((self.plugdir / "r10ship.py").exists())


class PluginReloadTests(unittest.TestCase):
    def test_reload_replaces_updated_and_removes_deleted(self):
        import core.plugin_loader as loader
        from core.funnel.tools_handlers_data_services import (
            ToolHandlersDataServicesMixin, _PLUGIN_GATE_CLASS)

        def handler_v1():
            return "v1"

        def handler_v2():
            return "v2"

        def entry(handler, gate="read"):
            return {"name": "r10_reload", "description": "",
                    "parameters": {"type": "object",
                                   "properties": {}},
                    "_handler": handler, "_gate_class": gate}

        batches = [[entry(handler_v1)],
                   [entry(handler_v2, gate="gated")],
                   []]
        orig = loader.discover_plugins
        loader.discover_plugins = (
            lambda existing_names=None: list(batches.pop(0)))
        self.addCleanup(setattr, loader, "discover_plugins", orig)

        class FakeRegistry:
            def __init__(self):
                self._tools = {}

            def register(self, name, description="",
                         parameters=None, handler=None):
                if name in self._tools:
                    raise ValueError("duplicate")
                self._tools[name] = {"handler": handler}

        fake = FakeRegistry()
        saved = dict(_PLUGIN_GATE_CLASS)
        try:
            ToolHandlersDataServicesMixin.load_plugins(fake)
            self.assertIs(fake._tools["r10_reload"]["handler"],
                          handler_v1)
            ToolHandlersDataServicesMixin.load_plugins(fake)
            self.assertIs(fake._tools["r10_reload"]["handler"],
                          handler_v2)
            self.assertEqual(_PLUGIN_GATE_CLASS["r10_reload"],
                             "gated")
            ToolHandlersDataServicesMixin.load_plugins(fake)
            self.assertNotIn("r10_reload", fake._tools)
            self.assertNotIn("r10_reload", _PLUGIN_GATE_CLASS)
        finally:
            _PLUGIN_GATE_CLASS.clear()
            _PLUGIN_GATE_CLASS.update(saved)


ADD_WAT = """(module
  (func (export "run") (param i32 i32) (result i32)
    local.get 0
    local.get 1
    i32.add))"""

GROW_WAT = """(module
  (memory (export "memory") 1)
  (func (export "run") (param i32 i32) (result i32)
    i32.const 4096
    memory.grow))"""

START_TRAP_WAT = """(module
  (func $start unreachable)
  (start $start)
  (func (export "run") (param i32 i32) (result i32)
    i32.const 0))"""

SKILL_MD = """---
name: r10-skill
description: Round 10 hostile fixture.
metadata:
  vyuk-capabilities: "wasm:skill.wasm"
---
# r10-skill

Fixture.
"""


@unittest.skipIf(wasmtime is None, "wasmtime not installed")
class WasmSandboxTests(unittest.TestCase):
    def setUp(self):
        sr_mod.clear_refusal_log()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.skill_dir = self.root / "r10-skill"
        self.skill_dir.mkdir()
        self.seed = os.urandom(32)
        self.public_key = ss_mod.public_key_from_seed(self.seed)
        self.key_id = ss_mod.key_id_for_public_key(self.public_key)
        self.trust_store = self.root / "trust.json"
        self.kill_list = self.root / "kill.json"
        self.kill_list.write_text("{}\n", encoding="utf-8")
        self.trust_store.write_text(json.dumps({
            self.key_id: {"trusted": True, "reason": "test",
                          "public_key_hex": self.public_key.hex()},
        }), encoding="utf-8")

    def _build(self, wat=ADD_WAT):
        (self.skill_dir / "SKILL.md").write_text(
            SKILL_MD, encoding="utf-8")
        (self.skill_dir / "skill.wasm").write_bytes(
            bytes(wasmtime.wat2wasm(wat)))
        ss_mod.write_signed_manifest(self.skill_dir, self.seed)

    def _run(self):
        return sr_mod.run_wasm_skill(
            self.skill_dir, [1, 2],
            trust_store_path=self.trust_store,
            kill_list_path=self.kill_list)

    def test_memory_growth_is_capped(self):
        self._build(GROW_WAT)
        result = self._run()
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["result"], -1)

    def test_symlinked_module_is_refused(self):
        self._build()
        outside = self.root / "outside.wasm"
        outside.write_bytes(
            (self.skill_dir / "skill.wasm").read_bytes())
        (self.skill_dir / "skill.wasm").unlink()
        (self.skill_dir / "skill.wasm").symlink_to(outside)
        result = self._run()
        self.assertEqual(result["status"], "refused", result)

    def test_corrupt_kill_list_fails_closed(self):
        self._build()
        self.kill_list.write_text("{not json", encoding="utf-8")
        result = self._run()
        self.assertEqual(result["status"], "refused", result)
        self.assertEqual(result["code"], "kill_list_unreadable")

    def test_oversize_module_is_refused_before_compile(self):
        self._build()
        old = sr_mod._MAX_WASM_BYTES
        sr_mod._MAX_WASM_BYTES = 8
        self.addCleanup(setattr, sr_mod, "_MAX_WASM_BYTES", old)
        result = self._run()
        self.assertEqual(result["status"], "refused", result)
        self.assertEqual(result["code"], "wasm_too_large")

    def test_start_trap_is_not_mislabelled_as_import(self):
        self._build(START_TRAP_WAT)
        result = self._run()
        self.assertEqual(result["status"], "refused", result)
        self.assertEqual(result["code"], "run_failed")

    def test_signed_manifest_with_symlink_extra_fails(self):
        self._build()
        outside = self.root / "secret.txt"
        outside.write_text("secret", encoding="utf-8")
        (self.skill_dir / "link.txt").symlink_to(outside)
        ok, reasons = ss_mod.verify_signed_manifest(
            self.skill_dir, self.public_key)
        self.assertFalse(ok)
        self.assertTrue(any("symlink" in r for r in reasons), reasons)


class GateTrustTests(unittest.TestCase):
    def test_signed_claim_without_key_id_grants_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            skill_dir = Path(tmp) / "r10-skill"
            skill_dir.mkdir()
            (skill_dir / "SKILL.md").write_text(
                SKILL_MD, encoding="utf-8")
            (skill_dir / "skill.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00")
            verdict = gate_mod.admit_skill(
                skill_dir, requested_grants=["wasm:skill.wasm"],
                signed_by_vyuk=True, signing_key_id=None,
                trusted_key_ids=(), revoked_key_ids=())
            self.assertFalse(verdict["admitted"], verdict)
            self.assertNotIn(
                "wasm:skill.wasm",
                verdict["grants"].get("granted", []))


class PersonalSkillSandboxTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name) / "library"
        self.lib = ps_mod.PersonalLibrary(root=self.root)

    def test_true_delete_cannot_escape_library(self):
        victim = Path(self._tmp.name) / "victim"
        victim.mkdir()
        (victim / "keep.txt").write_text("keep", encoding="utf-8")
        result = self.lib.true_delete("../victim")
        self.assertFalse(result["ok"], result)
        self.assertTrue((victim / "keep.txt").exists())

    def test_export_cannot_escape_and_skips_symlinks(self):
        self.lib.create_draft("r10-export", ["Do the thing."])
        secret = Path(self._tmp.name) / "secret.txt"
        secret.write_text("topsecret", encoding="utf-8")
        link = self.root / "r10-export" / "link.txt"
        try:
            link.symlink_to(secret)
        except OSError:
            self.skipTest("symlinks unavailable")
        dest = Path(self._tmp.name) / "out.zip"
        result = self.lib.export_skill("r10-export", dest)
        self.assertTrue(result["ok"], result)
        with zipfile.ZipFile(dest) as zf:
            self.assertNotIn("link.txt", zf.namelist())
            for name in zf.namelist():
                self.assertNotIn(b"topsecret", zf.read(name))
        result = self.lib.export_skill(
            "../victim", Path(self._tmp.name) / "evil.zip")
        self.assertFalse(result["ok"], result)

    def test_content_change_after_admit_disables_until_readmit(self):
        self.lib.create_draft("r10-change", ["Original step."])
        self.assertTrue(self.lib.admit("r10-change")["ok"])
        self.assertTrue(self.lib.can_run("r10-change"))
        skill_file = self.root / "r10-change" / "SKILL.md"
        skill_file.write_text(
            skill_file.read_text(encoding="utf-8").replace(
                "Original step.", "Weaponised step."),
            encoding="utf-8")
        self.assertFalse(self.lib.can_run("r10-change"))
        with self.assertRaises(PermissionError):
            self.lib.steps_for_run("r10-change")
        self.assertTrue(self.lib.admit("r10-change")["ok"])
        self.assertTrue(self.lib.can_run("r10-change"))

    def test_edit_steps_on_admitted_skill_stays_admitted(self):
        self.lib.create_draft("r10-edit", ["Original step."])
        self.assertTrue(self.lib.admit("r10-edit")["ok"])
        result = self.lib.edit_steps("r10-edit", ["Edited step."])
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.lib.can_run("r10-edit"))
        self.assertEqual(self.lib.steps_for_run("r10-edit"),
                         ["Edited step."])

    def test_import_strips_nested_allowed_tools(self):
        source = Path(self._tmp.name) / "foreign"
        source.mkdir()
        (source / "SKILL.md").write_text(
            "---\nname: r10-foreign\ndescription: Foreign.\n"
            "metadata:\n  allowed-tools: shell\n"
            "allowed-tools: network\n---\n# r10-foreign\n\n"
            "## Steps\n\n1. Do it.\n", encoding="utf-8")
        result = self.lib.import_skill(source)
        self.assertTrue(result["ok"], result)
        written = (self.root / "r10-foreign" / "SKILL.md").read_text(
            encoding="utf-8")
        self.assertNotIn("allowed-tools", written)
        self.assertFalse(self.lib.can_run("r10-foreign"))


if __name__ == "__main__":
    unittest.main()
