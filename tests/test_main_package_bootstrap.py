"""Source entrypoint package-name contract."""

import ast
import importlib
import sys
import tempfile
import types
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "main.py"


def _load_bootstrap():
    tree = ast.parse(MAIN.read_text(encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "_register_source_package")
    module = ast.Module(body=[function], type_ignores=[])
    namespace = {"Path": Path, "sys": sys, "types": types}
    exec(compile(module, str(MAIN), "exec"), namespace)
    return namespace[function.name]


class MainPackageBootstrapTests(unittest.TestCase):
    def test_source_root_is_importable_under_stable_package_name(self):
        previous = {
            name: module for name, module in sys.modules.items()
            if name == "voice_assistant"
            or name.startswith("voice_assistant.")
        }
        for name in previous:
            sys.modules.pop(name, None)

        try:
            with tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                core = root / "core"
                core.mkdir()
                (core / "__init__.py").write_text("", encoding="utf-8")
                (core / "bootstrap_probe.py").write_text(
                    "VALUE = 'checkout-root'\n", encoding="utf-8")

                _load_bootstrap()(root)
                probe = importlib.import_module(
                    "voice_assistant.core.bootstrap_probe")

                self.assertEqual(probe.VALUE, "checkout-root")
                self.assertEqual(
                    sys.modules["voice_assistant"].__path__,
                    [str(root.resolve())])
        finally:
            for name in tuple(sys.modules):
                if (name == "voice_assistant"
                        or name.startswith("voice_assistant.")):
                    sys.modules.pop(name, None)
            sys.modules.update(previous)

    def test_bootstrap_runs_before_package_imports(self):
        tree = ast.parse(MAIN.read_text(encoding="utf-8"))
        bootstrap_calls = [
            node.lineno for node in tree.body
            if isinstance(node, ast.Expr)
            and isinstance(node.value, ast.Call)
            and isinstance(node.value.func, ast.Name)
            and node.value.func.id == "_register_source_package"
        ]
        package_imports = [
            node.lineno for node in tree.body
            if isinstance(node, ast.ImportFrom)
            and (node.module or "").startswith("voice_assistant.")
        ]

        self.assertEqual(len(bootstrap_calls), 1)
        self.assertTrue(package_imports)
        self.assertLess(bootstrap_calls[0], min(package_imports))


if __name__ == "__main__":
    unittest.main()
