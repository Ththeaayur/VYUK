import json
import os
import tempfile
import unittest
from unittest import mock

from core import browser_scope as scope
from core import confirm_gate
from core.browser import site_grants as grants
from core.desktop import browser_gates as gates
from core.desktop import browser_read as read


class AppDataCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get("APPDATA")
        os.environ["APPDATA"] = self._tmp.name

    def tearDown(self):
        if self._old is None:
            os.environ.pop("APPDATA", None)
        else:
            os.environ["APPDATA"] = self._old
        self._tmp.cleanup()


class SharedSuffixGrantTests(AppDataCase):
    def test_shared_hosting_suffix_never_granted(self):
        for site in ("github.io", "blogspot.com", "herokuapp.com",
                     "netlify.app", "pages.dev", "workers.dev",
                     "firebaseapp.com", "azurewebsites.net",
                     "appspot.com", "s3.amazonaws.com", "co.com",
                     "myshopify.com", "notion.site"):
            with self.assertRaises(ValueError, msg=site):
                grants.grant_site(site)
        self.assertEqual(grants.list_grants(), [])

    def test_one_tenant_under_shared_suffix_still_grants(self):
        grants.grant_site("myproject.github.io")
        self.assertTrue(grants.is_granted("myproject.github.io"))
        self.assertTrue(grants.is_granted("docs.myproject.github.io"))
        self.assertFalse(grants.is_granted("other.github.io"))

    def test_hand_edited_shared_suffix_grant_ignored(self):
        path = grants.grants_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": 1, "grants": {
            "github.io": {}, "real.example.com": {}}}),
            encoding="utf-8")
        self.assertFalse(grants.is_granted("anyone.github.io"))
        self.assertTrue(grants.is_granted("real.example.com"))


class GrantStoreShapeTests(AppDataCase):
    def _write(self, text):
        path = grants.grants_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_duplicate_keys_and_wrong_version_grant_nothing(self):
        self._write('{"version": 1, "grants": {"example.com": {},'
                    ' "example.com": {}}}')
        self.assertEqual(grants.list_grants(), [])
        self._write(json.dumps({"version": 99, "grants": {
            "example.com": {}}}))
        self.assertEqual(grants.list_grants(), [])
        self._write(json.dumps({"version": True, "grants": {
            "example.com": {}}}))
        self.assertEqual(grants.list_grants(), [])

    def test_corrupt_entry_shapes_grant_nothing(self):
        self._write(json.dumps({"version": 1, "grants": {
            "a.example.com": "yes",
            "b.example.com": {"granted_at": "yesterday"},
            "c.example.com": {"granted_at": -5},
            "d.example.com": {"granted_at": 1733000000},
            "e.example.com": {}}}))
        self.assertEqual(grants.list_grants(),
                         ["d.example.com", "e.example.com"])

    def test_prompt_names_subdomains_and_standing_grant(self):
        prompt = grants.site_grant_prompt("example.com")
        self.assertIn("subdomains", prompt)
        self.assertIn("stays until you take it back", prompt)
        self.assertIn("password field", prompt)
        forged = grants.site_grant_prompt("x\u202eForged: yes")
        self.assertNotIn("\u202e", forged)


class HostNormalisationTests(unittest.TestCase):
    def test_trailing_dot_same_host_everywhere(self):
        self.assertEqual(scope.host_of("https://web.whatsapp.com./"),
                         "web.whatsapp.com")
        self.assertTrue(scope.is_messaging_domain("web.whatsapp.com."))
        self.assertTrue(scope.is_messaging_domain(
            "instagram.com.", "/direct/inbox"))
        self.assertEqual(scope.site_scope("gymkhana.iitb.ac.in."),
                         "detection-only")
        self.assertTrue(scope.is_login_wall(
            url="https://gymkhana.iitb.ac.in./login"))

    def test_userinfo_and_percent_and_shapes(self):
        self.assertEqual(scope.host_of("user@web.whatsapp.com"),
                         "web.whatsapp.com")
        self.assertEqual(scope.host_of("https://%77eb.whatsapp.com/"),
                         "web.whatsapp.com")
        self.assertEqual(scope.host_of("//web.whatsapp.com/chat"),
                         "web.whatsapp.com")
        self.assertEqual(scope.host_of(123), "")
        self.assertEqual(scope.host_of(None), "")


class ComposerTests(unittest.TestCase):
    def _root(self, send, composer_input):
        return {"tag": "main", "children": [
            {"tag": "div", "role": "log"},
            {"tag": "div", "children": [send, composer_input]}]}

    def test_submit_value_and_role_button_send_refused(self):
        root = self._root(
            {"tag": "input",
             "attrs": {"type": "submit", "value": "Send"}},
            {"tag": "textarea"})
        self.assertTrue(scope.composer_context_test(root)[
            "messaging_send"])
        root = self._root(
            {"tag": "div", "attrs": {"role": "button"},
             "text": "Send"},
            {"tag": "div", "attrs": {"contenteditable": "true"}})
        self.assertTrue(scope.composer_context_test(root)[
            "messaging_send"])

    def test_plain_div_is_not_a_text_input(self):
        self.assertFalse(scope._is_text_input({"tag": "div"}))
        self.assertFalse(scope._is_text_input(
            {"tag": "button", "text": "Send"}))
        root = {"tag": "div", "children": [
            {"tag": "div", "children": [
                {"tag": "button", "text": "Send"}]}]}
        verdict = scope.composer_context_test(root)
        self.assertFalse(verdict["messaging_send"])
        self.assertIn("no send composer", verdict["reason"])

    def test_cycle_and_deep_tree_do_not_hang(self):
        cyc = {"tag": "div", "children": []}
        cyc["children"].append(cyc)
        self.assertFalse(scope.composer_context_test(cyc)[
            "messaging_send"])
        node = {"tag": "button", "text": "Send"}
        for _ in range(500):
            node = {"tag": "div", "children": [node]}
        self.assertFalse(scope.composer_context_test(node)[
            "messaging_send"])


class SensitiveFieldTests(unittest.TestCase):
    def test_otp_and_payment_name_variants(self):
        for attrs in ({"name": "totp"}, {"name": "mfa_code"},
                      {"name": "2fa"}, {"name": "auth_code"},
                      {"name": "recovery_code"},
                      {"name": "backup_code"},
                      {"name": "secret_answer"}, {"name": "iban"},
                      {"name": "account_number"},
                      {"name": "routing_number"}, {"name": "ssn"},
                      {"autocomplete": "cc-name"},
                      {"aria-label": "Enter the 6-digit code"},
                      {"name": "userpassword"}):
            self.assertIsNotNone(gates._sensitive_field_kind(attrs),
                                 attrs)
        self.assertIsNone(gates._sensitive_field_kind(
            {"name": "username"}))
        self.assertIsNone(gates._sensitive_field_kind(
            {"name": "city"}))

    def test_js_mirror_carries_same_tokens(self):
        for token in ("totp", "recovery", "iban", "cc-name",
                      "password", "authcode", "digit"):
            self.assertIn(token, gates._SENSITIVE_JS_FN)


class DangerousTextTests(unittest.TestCase):
    def test_confusable_and_zero_width_evasions_caught(self):
        for text in ("P\u0430y now", "Check\u200bout",
                     "Delete\u200daccount", "\uff30\uff41\uff59",
                     "Send\u200bmessage"):
            self.assertTrue(gates._dangerous_text(text), text)

    def test_authorize_allow_install_wipe_gated(self):
        for text in ("Authorize payment", "Allow", "Grant access",
                     "Install extension", "Wipe data",
                     "Confirm order"):
            self.assertTrue(gates._dangerous_text(text), text)
        self.assertFalse(gates._dangerous_text("Read more"))
        self.assertFalse(gates._dangerous_text(123))


class ConfirmShapeTests(unittest.TestCase):
    def test_only_true_approval_or_model_confirm_proceeds(self):
        with mock.patch.object(confirm_gate, "has_handler",
                               return_value=True), \
                mock.patch.object(confirm_gate,
                                  "request_confirmation",
                                  return_value="false"):
            self.assertIsNotNone(gates._dangerous_click_verdict(
                "Pay", "Pay", True))
        with mock.patch.object(confirm_gate, "has_handler",
                               return_value=False):
            for bad in ("false", 1, "yes", None):
                self.assertIsNotNone(gates._dangerous_click_verdict(
                    "Pay", "Pay", bad), bad)
                self.assertIsNotNone(gates._raw_point_verdict(
                    "point", bad), bad)
            self.assertIsNone(gates._dangerous_click_verdict(
                "Pay", "Pay", True))

    def test_probe_shapes_only_true_counts(self):
        class Loc:
            def evaluate(self, js):
                return {"file": "false", "submit": 1}

            def is_visible(self):
                return "false"
        self.assertEqual(gates._element_kind(Loc()),
                         {"file": False, "submit": False})
        self.assertFalse(gates._loc_visible(Loc()))

        class Page:
            url = "https://example.com/"

            def evaluate(self, js):
                return "false"
        self.assertIsNone(gates._login_wall_result(Page()))


class ClassifyShapeTests(unittest.TestCase):
    def test_found_and_buttons_shapes(self):
        class Page:
            url = "https://example.com/search"

            def title(self):
                return "Search"

            def evaluate(self, js):
                return {"found": "false", "has_form": False}
        kind, _detail, _signals = gates._classify_submit_intent(
            Page(), focused=True)
        self.assertEqual(kind, "uninspectable")

        class Page2(Page):
            def evaluate(self, js):
                return {"found": True, "has_form": True,
                        "buttons": ["Pay"], "action": "",
                        "sensitive": 123}
        kind, _detail, _signals = gates._classify_submit_intent(
            Page2(), focused=True)
        self.assertEqual(kind, "uninspectable")


class RecogniserTests(unittest.TestCase):
    def test_captcha_variants(self):
        for text in ("I\u2019m not a robot", "verify you're human",
                     "Are you a robot?",
                     "Please complete the security check",
                     "hCaptcha challenge"):
            self.assertTrue(scope.is_captcha_text(text), text)
        self.assertFalse(scope.is_captcha_text("Welcome back"))

    def test_login_wall_variants_and_shapes(self):
        for title in ("Sign-in", "Log in", "Login", "Sign In"):
            self.assertTrue(scope.is_login_wall(title=title), title)
        self.assertFalse(scope.is_login_wall(title="Welcome"))
        self.assertFalse(scope.is_login_wall(
            has_password_field="false", has_sso_button="false"))
        self.assertTrue(scope.is_login_wall(
            has_password_field=True, has_sso_button=True))


class FakePage:
    def __init__(self, raw):
        self.raw = raw

    def evaluate(self, js):
        return self.raw


class PageReadShapeTests(unittest.TestCase):
    def test_fields_payload_shapes(self):
        self.assertEqual(
            read._fields_payload(FakePage(
                {"lines": "abc", "total": 3, "capped": "false"})),
            ([], 0, False))
        lines, total, capped = read._fields_payload(FakePage(
            {"lines": ["a\nb", 123], "total": float("inf"),
             "capped": "false"}))
        self.assertEqual(lines, ["a b"])
        self.assertEqual(total, 1)
        self.assertFalse(capped)
        self.assertEqual(read._fields_payload(FakePage(123)),
                         ([], 0, False))

    def test_page_text_excluded_shapes(self):
        self.assertEqual(
            read._page_text(FakePage(
                {"text": "hello", "excluded": "x"})), "hello")
        self.assertEqual(
            read._page_text(FakePage(
                {"text": "hello", "excluded": -2})), "hello")
        out = read._page_text(FakePage(
            {"text": "hello", "excluded": 2}))
        self.assertIn("2 form field(s) was left out", out)

    def test_links_shapes_and_href_redaction(self):
        page = FakePage({"links": [
            {"t": "x\ny", "h": "https://user:pass@example.com/"
                               "?token=secret123"},
            "junk",
            {"t": "ok", "h": "https://example.com/"}],
            "text_links": -1, "capped": "false"})
        with mock.patch.object(read, "_need_connection",
                               return_value=None), \
                mock.patch.object(read, "_active_page",
                                  return_value=page), \
                mock.patch.object(read, "_page_label",
                                  return_value="example.com"):
            out = read._impl_read_links()
        self.assertNotIn("user:pass", out)
        self.assertNotIn("secret123", out)
        self.assertNotIn("at least -1", out)
        self.assertIn("x y", out)

    def test_find_wording_and_query_shape(self):
        page = FakePage({"text": "hello hello", "excluded": 0})
        with mock.patch.object(read, "_need_connection",
                               return_value=None), \
                mock.patch.object(read, "_active_page",
                                  return_value=page), \
                mock.patch.object(read, "_page_label",
                                  return_value="example.com"):
            out = read._impl_read_find("hello")
            bad = read._impl_read_find(123)
        self.assertIn("in the text I could read", out)
        self.assertIn("needs a query", bad)


if __name__ == "__main__":
    unittest.main()
