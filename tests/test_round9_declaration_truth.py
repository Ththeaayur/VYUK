import inspect
import pathlib
import re
import sys
import types
import unittest

_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
if "voice_assistant" not in sys.modules:
    _pkg = types.ModuleType("voice_assistant")
    _pkg.__path__ = [str(_ROOT)]
    sys.modules["voice_assistant"] = _pkg

_CONDITIONAL_REQUIRED = {
    ("billing", "approval_ticket"),
    ("creative_rights_add", "attribution_required"),
    ("creative_rights_add", "attribution_text"),
    ("erp", "lines"),
    ("journal_action", "happened"),
    ("journal_action", "verification"),
    ("vehicle_routes", "vehicles"),
    ("vehicle_routes", "jobs"),
}


def _registry():
    from core.funnel.tools_registry import tools
    return tools


def _decls():
    return {d["name"]: d for d in _registry().get_declarations()}


def _unwrap(handler):
    seen = set()
    while id(handler) not in seen:
        seen.add(id(handler))
        wrapped = getattr(handler, "__wrapped__", None)
        if wrapped is None:
            func = getattr(handler, "__func__", None)
            if func is not None and getattr(func, "__wrapped__", None) is not None:
                handler = func
                continue
            return handler
        handler = wrapped
    return handler


class DeclarationTruthTests(unittest.TestCase):
    def test_schema_matches_handler_signatures(self):
        tools = _registry()
        decls = _decls()
        self.assertEqual(len(decls), 934)
        self.assertEqual(
            sum(len(d["parameters"].get("properties", {}))
                for d in decls.values()), 2468)
        for name, decl in decls.items():
            handler = _unwrap(tools._tools[name]["handler"])
            params = inspect.signature(handler).parameters
            named = {k: p for k, p in params.items()
                     if k not in ("self", "cls", "cancel_token")
                     and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD,
                                    inspect.Parameter.KEYWORD_ONLY)}
            has_var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD
                             for p in params.values())
            props = decl["parameters"].get("properties", {}) or {}
            required = set(decl["parameters"].get("required", []) or [])
            for prop in props:
                if not has_var_kw:
                    self.assertIn(prop, named, f"{name}.{prop}")
                self.assertTrue(props[prop].get("description"),
                                f"{name}.{prop} has no description")
            for key, param in named.items():
                if key in props and key not in required:
                    self.assertIsNot(param.default,
                                     inspect.Parameter.empty,
                                     f"{name}.{key} optional in schema "
                                     "but required by handler")

    def test_required_word_means_required_in_schema(self):
        for name, decl in _decls().items():
            required = set(decl["parameters"].get("required", []) or [])
            props = decl["parameters"].get("properties", {}) or {}
            for prop, schema in props.items():
                desc = (schema or {}).get("description", "")
                if (name, prop) in _CONDITIONAL_REQUIRED:
                    continue
                if re.search(r"\(required\)|\brequired\.", desc, re.I):
                    self.assertIn(prop, required,
                                  f"{name}.{prop} says required "
                                  "but schema makes it optional")

    def test_phase21_required_and_enums(self):
        tools = _registry()
        decls = _decls()
        expected = {
            "present_file": (["path"], None),
            "open_shared_doc": (["url"], None),
            "meeting_question": (["question"], None),
            "connect_other_pc": (["target"], None),
            "dev_workflow": (["workflow"],
                             ["run_tests", "git_status", "build",
                              "what_changed"]),
            "remote_control": (["action"],
                               ["click", "double_click", "right_click",
                                "scroll", "move", "type", "key", "screen",
                                "clipboard", "files", "download", "media",
                                "power", "status"]),
            "eyes_set_verbosity": (["level"], [1, 2, 3]),
            "legacy_record": (["action"], ["set", "get", "test"]),
        }
        for name, (required, enum) in expected.items():
            self.assertEqual(
                decls[name]["parameters"].get("required"), required, name)
            self.assertIsNotNone(tools.validate_args(name, {}), name)
            if enum is not None:
                prop = required[0]
                schema = decls[name]["parameters"]["properties"][prop]
                self.assertEqual(schema.get("enum"), enum, name)
                bad = {prop: "not-a-real-value"}
                self.assertIsNotNone(tools.validate_args(name, bad), name)

    def test_desktop_action_enums(self):
        decls = _decls()
        expected = {
            "goal_tracker": ["add", "list", "update", "remove"],
            "notes": ["add", "list", "read", "remove", "search"],
            "portfolio_tracker": ["add", "remove", "list", "total"],
            "voice_memos": ["list", "play", "stop"],
            "watchlist": ["add", "list", "mark_watched", "remove"],
            "wishlist": ["add", "list", "remove"],
        }
        for name, enum in expected.items():
            schema = decls[name]["parameters"]["properties"]["action"]
            self.assertEqual(schema.get("enum"), enum, name)
            if name != "voice_memos":
                self.assertEqual(
                    decls[name]["parameters"].get("required"),
                    ["action"], name)

    def test_fractional_and_whole_number_types(self):
        tools = _registry()
        decls = _decls()
        beat = decls["binaural_tone"]["parameters"]["properties"]["beat_hz"]
        self.assertEqual(beat["type"], "number")
        self.assertIsNone(tools.validate_args(
            "binaural_tone", {"beat_hz": 0.5}))
        renewal = decls["subscription_audit"]["parameters"][
            "properties"]["renewal_day"]
        self.assertEqual(renewal["type"], "integer")
        self.assertIsNone(tools.validate_args(
            "subscription_audit", {"action": "add", "renewal_day": 15}))
        self.assertIsNotNone(tools.validate_args(
            "subscription_audit", {"action": "add", "renewal_day": 15.9}))

    def test_screen_time_and_download_disclose_writes(self):
        decls = _decls()
        screen = decls["screen_time_today"]["description"]
        self.assertNotIn("Read-only", screen)
        self.assertIn("Writes only that counter", screen)
        download = decls["download_file"]["description"]
        self.assertIn("already exists", download)

    def test_confirm_legs_are_reachable_through_the_gate(self):
        from core.funnel.tool_classification import classify_call
        self.assertTrue(classify_call(
            "wake_on_lan", {"mac": "AA:BB:CC:DD:EE:FF"}
        ).needs_confirmation)
        self.assertTrue(classify_call(
            "mouse_settings", {"action": "set", "speed": 10}
        ).needs_confirmation)
        self.assertFalse(classify_call(
            "mouse_settings", {"action": "get"}).needs_confirmation)
        self.assertTrue(classify_call(
            "grocery_list", {"action": "clear"}).needs_confirmation)
        self.assertFalse(classify_call(
            "grocery_list", {"action": "show"}).needs_confirmation)
        tools = _registry()
        for name, args in (
                ("wake_on_lan", {"mac": "AA:BB:CC:DD:EE:FF",
                                 "confirm": True}),
                ("mouse_settings", {"action": "set", "confirm": True}),
                ("grocery_list", {"action": "clear", "confirm": True})):
            self.assertIsNotNone(tools.validate_args(name, args), name)
        for module_name, func_name in (
                ("core.skills_network_wake_shares", "wake_on_lan"),
                ("core.skills_network_display_input", "mouse_settings"),
                ("core.skills_kitchen_plan", "grocery_list")):
            module = __import__(module_name, fromlist=[func_name])
            source = inspect.getsource(getattr(module, func_name))
            self.assertNotIn("if not confirm", source, func_name)

    def test_wake_and_mouse_handlers_no_longer_refuse_on_confirm(self):
        from core.skills_network_display_input import mouse_settings
        from core.skills_network_wake_shares import wake_on_lan
        self.assertIn("MAC address", wake_on_lan("not-a-mac"))
        result = mouse_settings(action="set", speed=10)
        self.assertNotIn("Say yes to confirm", result)


if __name__ == "__main__":
    unittest.main()
