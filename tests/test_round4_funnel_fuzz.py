"""Round 4 funnel argument fuzz: malformed tool arguments must
refuse honestly through validation and dispatch, never crash
execute(), never reach the handler, and never hang. Covers the
structural scan, the schema validator, every declared schema in
the live registry, and the real funnel entry point with a
recording mock handler on an isolated registry."""

from __future__ import annotations

import math
import pathlib
import unittest

try:
    from _activity_guard import ActivityLogGuard, AuditLogGuard
except ImportError:
    from tests._activity_guard import ActivityLogGuard, AuditLogGuard

try:
    from _budget_isolation import restore_budget, snapshot_budget
except ImportError:
    from tests._budget_isolation import restore_budget, snapshot_budget

try:
    from core.funnel import tools_registry as tools_mod
    from core.funnel.tools_registry_validators import (
        _args_structure_problem,
        _validate_args_against_schema,
    )
except Exception as exc:
    raise unittest.SkipTest(f"tools unavailable: {exc}")

_PACKAGE_ROOT = pathlib.Path(__file__).resolve().parent.parent

_PROBE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "count": {"type": "integer"},
        "ratio": {"type": "number"},
        "label": {"type": "string"},
        "flag": {"type": "boolean"},
        "items": {"type": "array", "items": {"type": "integer"}},
        "nested": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"x": {"type": "integer"}},
            "required": ["x"],
        },
        "mode": {"type": "string", "enum": ["fast", "slow"]},
        "any": {"type": "object"},
    },
    "required": ["count"],
}

_BUDGET_SNAPSHOT = None
_RECEIPT_BASELINE = None


def _restore_receipts_to_baseline():
    global _RECEIPT_BASELINE
    path = _PACKAGE_ROOT / "data" / "tool_receipts.jsonl"
    if _RECEIPT_BASELINE is None:
        _RECEIPT_BASELINE = (
            path.exists(), path.read_bytes() if path.exists() else None)
    existed, blob = _RECEIPT_BASELINE
    if existed:
        path.write_bytes(blob or b"")
    elif path.exists():
        path.unlink()
    from core import tool_receipts
    tool_receipts.reset_default()


def setUpModule():
    global _BUDGET_SNAPSHOT, _RECEIPT_BASELINE
    _BUDGET_SNAPSHOT = snapshot_budget()
    path = _PACKAGE_ROOT / "data" / "tool_receipts.jsonl"
    _RECEIPT_BASELINE = (
        path.exists(), path.read_bytes() if path.exists() else None)
    _restore_receipts_to_baseline()


def tearDownModule():
    global _BUDGET_SNAPSHOT
    _restore_receipts_to_baseline()
    if _BUDGET_SNAPSHOT is not None:
        restore_budget(_BUDGET_SNAPSHOT)
        _BUDGET_SNAPSHOT = None


def _probe_registry(calls, name="unit_probe"):
    reg = object.__new__(tools_mod.ToolRegistry)
    reg._tools = {}

    def handler(**kwargs):
        calls.append(kwargs)
        return "ok"

    reg.register(name, "probe", dict(_PROBE_SCHEMA), handler)
    return reg


def _cyclic_dict():
    value = {}
    value["self"] = value
    return value


def _deep_dict(levels):
    root = {}
    cursor = root
    for _ in range(levels):
        nxt = {}
        cursor["any"] = nxt
        cursor = nxt
    return root


_GARBAGE_ARGS = [
    ("args none", None),
    ("args list", [1, 2]),
    ("args string", "count=3"),
    ("args int", 3),
    ("args bool", True),
    ("missing required", {}),
    ("extra field", {"count": 1, "zzz": 2}),
    ("non-text key", {"count": 1, 7: "x"}),
    ("tuple key", {"count": 1, (1, 2): "x"}),
    ("string for integer", {"count": "three"}),
    ("float for integer", {"count": 1.5}),
    ("float whole for integer", {"count": 1.0}),
    ("bool for integer", {"count": True}),
    ("none for integer", {"count": None}),
    ("list for integer", {"count": [3]}),
    ("dict for integer", {"count": {"x": 3}}),
    ("string for number", {"count": 1, "ratio": "half"}),
    ("bool for number", {"count": 1, "ratio": False}),
    ("nan number", {"count": 1, "ratio": float("nan")}),
    ("inf number", {"count": 1, "ratio": float("inf")}),
    ("negative inf number", {"count": 1, "ratio": float("-inf")}),
    ("nan nested in any", {"count": 1, "any": {"deep": [float("nan")]}}),
    ("huge integer", {"count": 10 ** 10000}),
    ("huge negative integer", {"count": -(10 ** 10000)}),
    ("integer past bit cap", {"count": 2 ** 256}),
    ("int for string", {"count": 1, "label": 42}),
    ("bytes for string", {"count": 1, "label": b"text"}),
    ("none for string", {"count": 1, "label": None}),
    ("surrogate string", {"count": 1, "label": "\ud800abc"}),
    ("surrogate key", {"count": 1, "any": {"\udfff": 1}}),
    ("overlong string", {"count": 1, "label": "x" * 1_100_000}),
    ("int for boolean", {"count": 1, "flag": 1}),
    ("string for boolean", {"count": 1, "flag": "yes"}),
    ("tuple for array", {"count": 1, "items": (1, 2)}),
    ("set for array", {"count": 1, "items": {1, 2}}),
    ("string item in integer array", {"count": 1, "items": [1, "x"]}),
    ("none item in integer array", {"count": 1, "items": [None]}),
    ("bool item in integer array", {"count": 1, "items": [True]}),
    ("nested list item", {"count": 1, "items": [[1]]}),
    ("string for object", {"count": 1, "nested": "x"}),
    ("nested wrong type", {"count": 1, "nested": {"x": "no"}}),
    ("nested missing required", {"count": 1, "nested": {}}),
    ("nested extra field", {"count": 1, "nested": {"x": 1, "y": 2}}),
    ("enum violation", {"count": 1, "mode": "warp"}),
    ("enum case violation", {"count": 1, "mode": "FAST"}),
    ("cyclic any object", {"count": 1, "any": _cyclic_dict()}),
    ("deep any object", {"count": 1, "any": _deep_dict(64)}),
    ("huge array", {"count": 1, "items": list(range(200000))}),
    ("many keys", {"count": 1, **{f"k{i}": i for i in range(200000)}}),
]

_VALID_ARGS = [
    ("plain", {"count": 3}),
    ("negative", {"count": -5, "ratio": -2.5}),
    ("zero", {"count": 0, "ratio": 0.0, "label": "", "flag": False}),
    ("large bounded integer", {"count": 2 ** 200}),
    ("large bounded float", {"count": 1, "ratio": 1e308}),
    ("unicode", {"count": 1, "label": "\u202eabc\U0001f600\u00e9"}),
    ("null byte in text", {"count": 1, "label": "a\x00b"}),
    ("array", {"count": 1, "items": list(range(1000))}),
    ("nested", {"count": 1, "nested": {"x": -1}}),
    ("any object", {"count": 1, "any": {"a": [1, "x", None, True]}}),
]


class ValidatorFuzzTests(unittest.TestCase):
    def test_garbage_args_refuse_with_bounded_ascii_message(self):
        for label, args in _GARBAGE_ARGS:
            with self.subTest(label=label):
                problem = _validate_args_against_schema(
                    "unit_probe", args, _PROBE_SCHEMA)
                self.assertIsNotNone(problem)
                self.assertLess(len(problem), 1000)
                problem.encode("ascii")

    def test_valid_args_pass(self):
        for label, args in _VALID_ARGS:
            with self.subTest(label=label):
                self.assertIsNone(_validate_args_against_schema(
                    "unit_probe", args, _PROBE_SCHEMA))

    def test_string_at_cap_passes_and_over_cap_refuses(self):
        at_cap = {"count": 1, "label": "x" * 1_000_000}
        self.assertIsNone(_validate_args_against_schema(
            "unit_probe", at_cap, _PROBE_SCHEMA))
        over_cap = {"count": 1, "label": "x" * 1_000_001}
        self.assertIsNotNone(_validate_args_against_schema(
            "unit_probe", over_cap, _PROBE_SCHEMA))

    def test_structure_depth_boundary(self):
        self.assertIsNone(_args_structure_problem(
            "unit_probe", {"any": _deep_dict(20)}))
        self.assertIsNotNone(_args_structure_problem(
            "unit_probe", {"any": _deep_dict(64)}))

    def test_enum_error_echo_is_bounded(self):
        problem = _validate_args_against_schema(
            "unit_probe", {"count": 1, "mode": "x" * 500000},
            _PROBE_SCHEMA)
        self.assertIsNotNone(problem)
        self.assertLess(len(problem), 1000)
        self.assertIn("truncated", problem)

    def test_keyword_schemas_never_raise(self):
        cases = [
            ({"value": 10 ** 400},
             {"type": "object", "properties": {
                 "value": {"type": "number", "multipleOf": 0.1}}}),
            ({"value": float("nan")},
             {"type": "object", "properties": {
                 "value": {"type": "number", "minimum": 0,
                           "maximum": 10}}}),
            ({"value": "x" * 200000},
             {"type": "object", "properties": {
                 "value": {"type": "string", "pattern": "^a+$"}}}),
            ({"value": "b" * 5000},
             {"type": "object", "properties": {
                 "value": {"type": "string", "pattern": "^a+$"}}}),
            ({"value": [_cyclic_dict(), _cyclic_dict()]},
             {"type": "object", "properties": {
                 "value": {"type": "array", "uniqueItems": True}}}),
            ({"value": [1, 1.0]},
             {"type": "object", "properties": {
                 "value": {"type": "array", "uniqueItems": True}}}),
            ({"value": "x" * 500000},
             {"type": "object", "properties": {
                 "value": {"const": "fixed"}}}),
        ]
        for args, schema in cases:
            problem = _validate_args_against_schema(
                "unit_probe", args, schema)
            self.assertIsNotNone(problem)
            self.assertLess(len(problem), 1000)

    def test_unique_items_large_array_completes(self):
        schema = {"type": "object", "properties": {
            "value": {"type": "array", "uniqueItems": True}}}
        args = {"value": list(range(20000))}
        self.assertIsNone(_validate_args_against_schema(
            "unit_probe", args, schema))
        args["value"].append(0)
        self.assertIsNotNone(_validate_args_against_schema(
            "unit_probe", args, schema))
        self.assertIsNone(_validate_args_against_schema(
            "unit_probe", {"value": [True, 1]}, schema))


class DeclaredSchemaSweepTests(unittest.TestCase):
    def test_every_declared_schema_refuses_garbage(self):
        from core.funnel.tools_registry import tools

        wrong_type = {
            "string": 12345,
            "integer": "not-a-number",
            "number": "not-a-number",
            "boolean": "not-a-boolean",
            "object": "not-an-object",
            "array": "not-an-array",
            "null": "not-null",
        }
        checked = 0
        for decl in tools.get_declarations():
            name = decl["name"]
            params = decl.get("parameters") or {}
            properties = params.get("properties") or {}
            with self.subTest(tool=name):
                for bad_args in (None, [1], "text", 5):
                    self.assertIsNotNone(
                        tools.validate_args(name, bad_args))
                    checked += 1
                self.assertIsNotNone(tools.validate_args(
                    name, {"__fuzz_extra__": float("nan")}))
                checked += 1
                if params.get("additionalProperties") is False:
                    self.assertIsNotNone(tools.validate_args(
                        name, {"__fuzz_extra__": 1}))
                    checked += 1
                if params.get("required"):
                    self.assertIsNotNone(
                        tools.validate_args(name, {}))
                    checked += 1
                for field, spec in properties.items():
                    if not isinstance(spec, dict):
                        continue
                    declared = spec.get("type")
                    if isinstance(declared, str) \
                            and declared in wrong_type:
                        self.assertIsNotNone(tools.validate_args(
                            name, {field: wrong_type[declared]}))
                        checked += 1
                        self.assertIsNotNone(tools.validate_args(
                            name, {field: None}))
                        checked += 1
                    elif isinstance(declared, list):
                        self.assertIsNotNone(tools.validate_args(
                            name, {field: {"__fuzz__": 1}}))
                        checked += 1
                    elif "anyOf" in spec:
                        self.assertIsNotNone(tools.validate_args(
                            name, {field: [None]}))
                        checked += 1
                    enum = spec.get("enum")
                    if isinstance(enum, list) and enum:
                        sentinel = "__fuzz_not_a_choice__"
                        if sentinel not in enum:
                            self.assertIsNotNone(tools.validate_args(
                                name, {field: sentinel}))
                            checked += 1
        self.assertGreater(checked, 5000)


class ExecuteFuzzTests(unittest.TestCase):
    def setUp(self):
        _restore_receipts_to_baseline()
        from core import confirm_gate
        confirm_gate.register_handler(lambda *a, **k: True)
        self.addCleanup(confirm_gate.clear_handler)
        self._guard = ActivityLogGuard(_PACKAGE_ROOT)
        self._guard.__enter__()
        self._audit_guard = AuditLogGuard(_PACKAGE_ROOT)
        self._audit_guard.__enter__()
        self.calls = []
        self.reg = _probe_registry(self.calls)

    def tearDown(self):
        self._audit_guard.__exit__(None, None, None)
        self._guard.__exit__(None, None, None)

    def test_garbage_never_reaches_handler(self):
        for label, args in _GARBAGE_ARGS:
            with self.subTest(label=label):
                self.calls.clear()
                out = self.reg.execute("unit_probe", args)
                self.assertEqual(self.calls, [])
                self.assertEqual(out["status"], "refused")
                self.assertEqual(out["kind"], "validation")
                self.assertLess(len(out["message"]), 1000)
                out["message"].encode("ascii")

    def test_valid_calls_still_run(self):
        for label, args in _VALID_ARGS:
            with self.subTest(label=label):
                self.calls.clear()
                out = self.reg.execute("unit_probe", args)
                self.assertEqual(out["status"], "success")
                self.assertEqual(len(self.calls), 1)

    def test_garbage_tool_names_refuse_without_raising(self):
        for name in (None, 5, ["unit_probe"], {"name": "x"},
                     "x" * 100000, "\ud800", b"unit_probe"):
            with self.subTest(name=type(name).__name__):
                out = self.reg.execute(name, {"count": 1})
                self.assertEqual(out["status"], "refused")
                self.assertEqual(out["kind"], "validation")
                self.assertLess(len(out["message"]), 1000)
        self.assertEqual(self.calls, [])

    def test_unknown_tool_message_is_bounded(self):
        out = self.reg.execute("no_such_tool_" + "x" * 200, {})
        self.assertEqual(out["kind"], "unavailable")
        self.assertLess(len(out["message"]), 1000)
        self.assertEqual(
            self.reg.validate_args(["unit_probe"], {}),
            "Unknown tool: (invalid name)")

    def test_read_class_garbage_never_reaches_handler(self):
        from core.funnel.tool_classification import _READ_ONLY_TOOLS

        read_name = sorted(_READ_ONLY_TOOLS)[0]
        calls = []
        reg = _probe_registry(calls, name=read_name)
        for label, args in (
                ("huge integer", {"count": 10 ** 10000}),
                ("nan", {"count": 1, "ratio": float("nan")}),
                ("cyclic", {"count": 1, "any": _cyclic_dict()}),
                ("overlong", {"count": 1, "label": "x" * 1_100_000}),
                ("surrogate", {"count": 1, "label": "\ud800"})):
            with self.subTest(label=label):
                out = reg.execute(read_name, args)
                self.assertEqual(out["status"], "refused")
                self.assertEqual(out["kind"], "validation")
        self.assertEqual(calls, [])

    def test_non_finite_never_serializes_as_success(self):
        for value in (math.nan, math.inf, -math.inf):
            out = self.reg.execute(
                "unit_probe", {"count": 1, "ratio": value})
            self.assertEqual(out["kind"], "validation")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
