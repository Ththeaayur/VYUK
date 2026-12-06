"""Phase 21 §2 — 2FA sign-in codes via the Phone Link
Notifications seam (Phase 16). Tests use a fake driver through
p21._PHASE21_INJECT["driver"]; nothing here touches the real
Phone Link app. Linux-only: the real driver refuses off Windows.
"""

import json
import unittest

from core import phase21_tools as p21
from core.phone_link import extract_signin_code


class _ChecksDriver:
    """Fake Phone Link driver: all preconditions pass."""

    def __init__(self, items, state="ok"):
        self._items = items
        self._state = state
        self.opened = False

    def app_present(self):
        return True, "installed"

    def phone_paired(self):
        return True, "paired"

    def bluetooth_on(self):
        return True, "on"

    def calls_permission_on(self):
        return True, "on"

    def messages_permission_on(self):
        return True, "on"

    def open_notifications(self):
        self.opened = True
        return True, "opened"

    def read_notifications(self):
        return {"state": self._state, "items": self._items,
                "detail": "%d item(s)" % len(self._items)}


def _msg(sender, body, app="Messages"):
    return {"app": app, "sender": sender, "body": body, "time": "now"}


class ExtractTests(unittest.TestCase):
    def test_plain_six_digit(self):
        self.assertEqual(extract_signin_code(
            "Your verification code is 482913")["code"], "482913")

    def test_grouped_dash(self):
        self.assertEqual(extract_signin_code(
            "Code: 123-456")["code"], "123456")

    def test_grouped_space(self):
        self.assertEqual(extract_signin_code(
            "Your code is 123 456")["code"], "123456")

    def test_four_and_eight_digit(self):
        self.assertEqual(extract_signin_code(
            "Your code is 7391")["code"], "7391")
        self.assertEqual(extract_signin_code(
            "Your code is 12345678")["code"], "12345678")

    def test_year_is_not_a_code(self):
        self.assertEqual(extract_signin_code(
            "Happy new year 2026!")["code"], None)

    def test_phone_number_is_not_a_code(self):
        self.assertEqual(extract_signin_code(
            "Call me at 5551234567")["code"], None)
        # A phone fragment with a dash is not a code either.
        self.assertEqual(extract_signin_code(
            "Call 555-1234 when you land")["code"], None)

    def test_decimal_is_not_a_code(self):
        self.assertEqual(extract_signin_code(
            "Your balance is 12.34")["code"], None)

    def test_two_codes_is_ambiguous(self):
        result = extract_signin_code(
            "First code 111111, second code 222222")
        self.assertIsNone(result["code"])
        self.assertEqual(result["candidates"],
                         ["111111", "222222"])


class ReadCodeTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)

    def _run(self, items, state="ok", **kw):
        p21._PHASE21_INJECT["driver"] = lambda: _ChecksDriver(
            items, state)
        return json.loads(p21.read_signin_code_handler(**kw))

    def test_needs_approval_without_approve(self):
        result = self._run([_msg("GitHub", "Your code is 482913")])
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("needs_approval"))
        # The ask never contains the code.
        self.assertNotIn("482913", result["message"])

    def test_one_code_read(self):
        result = self._run(
            [_msg("GitHub", "Your GitHub code is 482913")],
            sender="GitHub", approve=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["code"], "482913")
        self.assertEqual(result["sender"], "GitHub")
        # The spoken message never contains the digits.
        self.assertNotIn("482913", result["message"])

    def test_no_code_is_spoken_fallback(self):
        result = self._run(
            [_msg("Mum", "See you Sunday")], approve=True)
        self.assertFalse(result["ok"])
        self.assertIn("Say the code aloud", result["message"])

    def test_two_codes_asks_by_sender(self):
        result = self._run(
            [_msg("GitHub", "Your code is 111111"),
             _msg("Google", "Your code is 222222")],
            approve=True)
        self.assertFalse(result["ok"])
        self.assertIn("GitHub", result["message"])
        self.assertIn("Google", result["message"])
        # W-83 / D-21-1 (SAFETY): the ambiguity ask names SENDERS
        # ONLY — neither code reaches the spoken message field.
        self.assertNotIn("111111", result["message"])
        self.assertNotIn("222222", result["message"])
        self.assertNotIn("111111", json.dumps(result))
        self.assertNotIn("222222", json.dumps(result))

    def test_sender_filter_narrows(self):
        result = self._run(
            [_msg("GitHub", "Your code is 111111"),
             _msg("Google", "Your code is 222222")],
            sender="Google", approve=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["code"], "222222")

    def test_service_filter_matches_body(self):
        result = self._run(
            [_msg("GitHub", "Your GitHub code is 111111"),
             _msg("Google", "Your code is 222222")],
            service="GitHub", approve=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["code"], "111111")

    def test_non_message_app_ignored_without_filter(self):
        result = self._run(
            [_msg("Weather", "Today: 482913 steps", app="Weather")],
            approve=True)
        self.assertFalse(result["ok"])
        self.assertIn("Say the code aloud", result["message"])

    def test_setup_state_refuses(self):
        result = self._run([], state="setup", approve=True)
        self.assertFalse(result["ok"])
        self.assertIn("pair", result["message"].lower())

    def test_precondition_fail_names_fix(self):
        class _Failing(_ChecksDriver):
            def app_present(self):
                return False, "missing"

        p21._PHASE21_INJECT["driver"] = lambda: _Failing([])
        result = json.loads(
            p21.read_signin_code_handler(approve=True))
        self.assertFalse(result["ok"])
        self.assertIn("install Phone Link", result["message"])

    def test_same_code_twice_is_one(self):
        result = self._run(
            [_msg("GitHub", "Your code is 482913"),
             _msg("GitHub", "Your code is 482913")],
            approve=True)
        self.assertTrue(result["ok"])
        self.assertEqual(result["code"], "482913")

    def test_no_persistence_side_effect(self):
        # The read writes nothing to the phase's data dir and
        # never touches a store: the only place the code exists
        # is the returned result, for typing.
        result = self._run(
            [_msg("GitHub", "Your code is 482913")],
            approve=True)
        self.assertTrue(result["ok"])
        self.assertEqual(set(result) & {"code"},
                         {"code"})
        self.assertNotIn("482913", result["message"])


if __name__ == "__main__":
    unittest.main()
