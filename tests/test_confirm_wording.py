import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _allowed_ids(tree):
    allowed = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef,
                             ast.AsyncFunctionDef, ast.ClassDef)):
            if (node.body and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)):
                allowed.add(id(node.body[0].value))
        if isinstance(node, ast.keyword) and node.arg == "description":
            for child in ast.walk(node.value):
                allowed.add(id(child))
        if isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if (isinstance(key, ast.Constant)
                        and key.value == "description"):
                    for child in ast.walk(value):
                        allowed.add(id(child))
    return allowed


class ConfirmWordingTests(unittest.TestCase):
    def test_no_result_string_carries_confirm_jargon(self):
        offenders = []
        for path in sorted((ROOT / "core").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            allowed = _allowed_ids(tree)
            for node in ast.walk(tree):
                if (isinstance(node, ast.Constant)
                        and isinstance(node.value, str)
                        and "confirm=true" in node.value
                        and id(node) not in allowed):
                    offenders.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}")
        self.assertEqual(offenders, [])

    def test_refusal_detector_matches_plain_wording(self):
        from core.funnel.tool_result import is_refusal_text

        self.assertTrue(is_refusal_text(
            "Creating a restore point needs the user's OK in "
            "VYUK's window. Say yes to confirm it in VYUK's window."))

    def test_descriptions_name_the_capability(self):
        from core.funnel.tools_registry import tools

        decls = {d["name"]: d["description"]
                 for d in tools.get_declarations()}
        self.assertIn("attached", decls["send_email"])
        self.assertIn("attachments", decls["send_email"])
        for action in ("desktop_list", "desktop_switch",
                       "desktop_move", "desktop_pin",
                       "desktop_unpin"):
            self.assertIn(action, decls["window_control"])
        self.assertIn("virtual desktops", decls["window_control"])
        self.assertIn("fix a bug", decls["replace_in_file"])
        self.assertIn("click_by_mark", decls["screen_look"])
        self.assertIn("click_text", decls["ocr_screen"])
        self.assertIn("download_file", decls["web_search"])
        self.assertIn("web_search", decls["download_file"])
        self.assertIn("create a file", decls["file_control"])

    def test_cloud_text_prompt_carries_chain_and_contract(self):
        from core.voice.cloud_text_client import GroqSession

        prompt = GroqSession()._build_system_prompt()
        self.assertIn("A build is not a goal loop", prompt)
        self.assertIn("chain of tool calls", prompt)
        self.assertIn("Multi-step goals: free-form goal loops",
                      prompt)

    def test_local_tail_steer_allows_chaining(self):
        for name in ("local_client_builtin.py",
                     "local_client_ollama.py"):
            source = (ROOT / "core" / "voice" / name).read_text(
                encoding="utf-8")
            self.assertIn("chain replies for a", source, name)
            self.assertNotIn("prefer one tool call at a time",
                             source, name)


if __name__ == "__main__":
    unittest.main()
