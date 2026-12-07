"""Brain track Phase 1 — client centralization drift test.

Brain track Rev 5, Phase 1: ONE function for every Gemini call.
Every ``genai.Client(`` construction in the product must live in
``core/gemini_oauth.py`` and only inside ``build_bearer_client`` /
``build_key_client`` (the factories behind the ``build_client_for_auth``
dispatcher); and no call site in ``core/voice_agent.py`` or
``core/prompt_tune.py`` may read ``config.api_key`` any more (both
now resolve through ``gemini_oauth.build_oauth_client``).

NOTE on the count: the plan's "exactly one construction site" is
NOT asserted as a literal count of 1 — the A15 fallback means
``build_bearer_client`` itself holds two sites (the primary
construction plus the fallback when the private header surface
moved). The rule asserted here is location + enclosing function,
not a count.

AST-based, stdlib only (the tests/test_packaging_drift.py style).
Fixtures only — no client is ever constructed, no network, no key.
"""

import ast
import unittest
from pathlib import Path

TREE_ROOT = Path(__file__).resolve().parent.parent

ALLOWED_FILE = TREE_ROOT / "core" / "gemini_oauth.py"
ALLOWED_FUNCTIONS = {"build_bearer_client", "build_key_client"}

# The two files whose direct key reads Phase 1 closed. core/config.py
# is NOT in scope here: it OWNS the field (and its migration writer
# _resolve_migrated_gemini_key writes it from the vault) — that is
# the field's home, not a call site.
NO_API_KEY_READ_FILES = (
    TREE_ROOT / "core" / "voice_agent.py",
    TREE_ROOT / "core" / "prompt_tune.py",
)


def _enclosing_function(tree, node):
    """Name of the innermost FunctionDef enclosing `node`, or None."""
    found = [None]

    class _Finder(ast.NodeVisitor):
        def __init__(self):
            self.stack = []

        def visit_FunctionDef(self, node_inner):
            self.stack.append(node_inner.name)
            self.generic_visit(node_inner)
            self.stack.pop()

        def visit_AsyncFunctionDef(self, node_inner):
            self.stack.append(node_inner.name)
            self.generic_visit(node_inner)
            self.stack.pop()

        def generic_visit(self, node_inner):
            if node_inner is node:
                found[0] = self.stack[-1] if self.stack else None
                return
            super().generic_visit(node_inner)

    _Finder().visit(tree)
    return found[0]


def _client_constructions(path):
    """(line, enclosing-function) for every genai.Client( call in a file."""
    tree = ast.parse(path.read_text(encoding="utf-8"),
                     filename=str(path))
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (isinstance(func, ast.Attribute)
                and func.attr == "Client"
                and isinstance(func.value, ast.Name)
                and func.value.id == "genai"):
            out.append((node.lineno, _enclosing_function(tree, node)))
    return out


def _api_key_reads(path):
    """Line numbers reading config.api_key in a file — either the
    attribute form (config.api_key) or getattr(config, "api_key")."""
    tree = ast.parse(path.read_text(encoding="utf-8"),
                     filename=str(path))
    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "api_key":
            if isinstance(node.value, ast.Name) and node.value.id == "config":
                lines.append(node.lineno)
        elif isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Name) and func.id == "getattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[0], ast.Name)
                    and node.args[0].id == "config"
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value == "api_key"):
                lines.append(node.lineno)
    return sorted(lines)


class BrainClientDriftTests(unittest.TestCase):
    def test_every_genai_client_construction_is_central(self):
        bad = []
        found = []
        for root in (TREE_ROOT / "core", TREE_ROOT / "gui"):
            for path in sorted(root.rglob("*.py")):
                for lineno, func in _client_constructions(path):
                    found.append((str(path.relative_to(TREE_ROOT)),
                                  lineno, func))
                    if (path != ALLOWED_FILE
                            or func not in ALLOWED_FUNCTIONS):
                        bad.append((str(path.relative_to(TREE_ROOT)),
                                    lineno, func))
        # The central factories exist and hold the sites (not a
        # count of 1 — see the module note on the A15 fallback).
        self.assertTrue(found, "no genai.Client( site found at all")
        self.assertEqual(
            bad, [],
            "genai.Client( outside core/gemini_oauth.py "
            "build_bearer_client/build_key_client: %s (all sites: %s)"
            % (bad, found))

    def test_central_factories_hold_the_constructions(self):
        by_func = {}
        for lineno, func in _client_constructions(ALLOWED_FILE):
            by_func.setdefault(func, []).append(lineno)
        self.assertIn("build_bearer_client", by_func)
        self.assertIn("build_key_client", by_func)
        self.assertEqual(sorted(by_func), ["build_bearer_client",
                                           "build_key_client"])

    def test_no_config_api_key_read_in_voice_agent_or_prompt_tune(self):
        for path in NO_API_KEY_READ_FILES:
            reads = _api_key_reads(path)
            self.assertEqual(
                reads, [],
                "%s still reads config.api_key at lines %s — "
                "Phase 1 closed that door (resolve through "
                "core/gemini_oauth.build_oauth_client)"
                % (path.relative_to(TREE_ROOT), reads))
