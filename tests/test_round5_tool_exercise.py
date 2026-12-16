import errno
import json
import unittest

from core import confirm_gate
from core.funnel import tools_gate
from core.funnel.tools_registry import ToolRegistry
from core.funnel.tools_registry_exec_dispatch import _plain_handler_error
from core.skills_web_research import _PinnedHTTPSHandler
from core.triage3_identity_redact_select import _err


class PinnedHttpsHandlerTests(unittest.TestCase):
    def test_https_open_passes_context_without_check_hostname(self):
        handler = _PinnedHTTPSHandler()
        captured = {}

        def fake_do_open(factory, req, **kwargs):
            captured["factory"] = factory
            captured["req"] = req
            captured["kwargs"] = kwargs
            return "opened"

        handler.do_open = fake_do_open
        result = handler.https_open(object())
        self.assertEqual(result, "opened")
        self.assertIn("context", captured["kwargs"])
        self.assertNotIn("check_hostname", captured["kwargs"])


class PlainHandlerErrorTests(unittest.TestCase):
    def test_filename_too_long_is_plain(self):
        exc = OSError(errno.ENAMETOOLONG, "File name too long", "x" * 500)
        text = _plain_handler_error(exc)
        self.assertIn("too long for this PC", text)
        self.assertNotIn("Errno", text)
        self.assertLess(len(text), 220)

    def test_empty_exception_is_plain(self):
        text = _plain_handler_error(ValueError())
        self.assertNotIn("ValueError", text)
        self.assertIn("Try again", text)

    def test_funnel_message_is_plain(self):
        tools_gate.set_session_provenance("user")
        confirm_gate.register_handler(lambda name, summary: True)
        self.addCleanup(confirm_gate.clear_handler)
        self.addCleanup(tools_gate.set_session_provenance, "unknown")
        registry = ToolRegistry()

        def boom():
            raise OSError(errno.ENAMETOOLONG, "File name too long", "x" * 500)

        registry.register(
            "round5_boom_tool", "Raises a long-name error.",
            {"type": "object", "properties": {}}, boom)
        result = registry.execute("round5_boom_tool", {})
        self.assertIn("too long for this PC", result.get("message", ""))
        self.assertNotIn("Errno", result.get("message", ""))


class StudyErrorTests(unittest.TestCase):
    def test_key_error_names_the_missing_field(self):
        payload = json.loads(_err(KeyError("subject")))
        self.assertEqual(payload["status"], "error")
        self.assertIn("subject", payload["message"])
        self.assertIn("missing", payload["message"])


if __name__ == "__main__":
    unittest.main()
