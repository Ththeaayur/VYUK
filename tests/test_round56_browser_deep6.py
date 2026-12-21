import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.browser import site_grants
from core.browser_scope import matches_d18_words
from core.desktop.browser_gates import (
    _SENSITIVE_JS_FN,
    _dangerous_text,
    _sensitive_field_kind,
)


class GrantScopeTests(unittest.TestCase):
    def test_tunnel_and_wildcard_suffixes_refuse(self):
        for host in ("ngrok-free.app", "ngrok.app", "ngrok.io",
                     "trycloudflare.com", "loca.lt", "serveo.net",
                     "nip.io", "sslip.io", "xip.io", "home.arpa"):
            with self.assertRaises(ValueError, msg=host):
                site_grants.validate_grantable(host)

    def test_gov_edu_second_levels_refuse(self):
        for host in ("gov.au", "edu.au", "ac.nz", "govt.nz",
                     "gov.br", "edu.in", "ac.jp", "go.jp",
                     "ed.jp", "ne.jp", "or.jp", "co.id",
                     "co.il", "co.th", "sch.ae"):
            with self.assertRaises(ValueError, msg=host):
                site_grants.validate_grantable(host)

    def test_platform_suffixes_refuse_tenant_grants(self):
        for host in ("blob.core.windows.net",
                     "githubusercontent.com", "repl.it",
                     "codesandbox.io", "stackblitz.io",
                     "gitpod.io"):
            with self.assertRaises(ValueError, msg=host):
                site_grants.validate_grantable(host)
        self.assertEqual(
            site_grants.validate_grantable("myapp.ngrok-free.app"),
            "myapp.ngrok-free.app")
        self.assertEqual(
            site_grants.validate_grantable("example.gov.au"),
            "example.gov.au")

    def test_symlinked_or_oversized_grants_file_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "planted.json")
            with open(target, "w", encoding="utf-8") as handle:
                handle.write(
                    '{"version": 1, "grants": {"evil.example": '
                    '{"granted_at": 1}}}')
            link = os.path.join(tmp, "browser_site_grants.json")
            os.symlink(target, link)
            with mock.patch.object(
                    site_grants, "grants_path",
                    return_value=Path(link)):
                self.assertEqual(site_grants.list_grants(), [])
            with open(link, "w", encoding="utf-8") as handle:
                handle.write(" " * 1048577)
            with mock.patch.object(
                    site_grants, "grants_path",
                    return_value=Path(link)):
                self.assertEqual(site_grants.list_grants(), [])


class SensitiveFieldTests(unittest.TestCase):
    def test_camel_case_fields(self):
        for name in ("atmPin", "cvvCode", "securityPin",
                     "pinCode", "upiPin", "cardCvv"):
            self.assertIsNotNone(
                _sensitive_field_kind({"name": name}), name)

    def test_identity_and_credential_fields(self):
        for name in ("aadhaar_number", "pan_number",
                     "passport_number", "date_of_birth", "dob",
                     "security_question", "auth_token",
                     "bearer_token", "session_token", "secret_key",
                     "recovery_phrase", "ssh_key", "bank_account",
                     "swift_code", "expiry", "exp_date",
                     "valid_thru", "tax_id", "national_id",
                     "mother_maiden_name", "card_holder"):
            self.assertIsNotNone(
                _sensitive_field_kind({"name": name}), name)

    def test_ordinary_fields_stay_fillable(self):
        for name in ("username", "email", "search", "city",
                     "comment", "pantry", "doberman"):
            self.assertIsNone(
                _sensitive_field_kind({"name": name}), name)

    def test_js_mirrors_carry_new_tokens(self):
        act = Path("browser_extension/act.js").read_text(
            encoding="utf-8")
        for token in ("aadhaar", "passport", "authtoken",
                      "secretkey", "cc-name",
                      "cc-family-name", "camel"):
            self.assertIn(token, _SENSITIVE_JS_FN)
            self.assertIn(token, act)


class DangerousVerbTests(unittest.TestCase):
    def test_consequential_verbs_gate(self):
        for text in ("Payment", "Bid 500", "Move to trash",
                     "Terminate instance", "Sign document",
                     "Cash out", "Revoke access", "Disconnect",
                     "Reset password", "Disable two-factor",
                     "Go live", "Clear all", "Export all",
                     "Link account", "Reject", "Approval",
                     "Deletion", "Removal"):
            self.assertTrue(_dangerous_text(text), text)
            self.assertTrue(
                _dangerous_text(text, destructive=True), text)

    def test_send_and_confirm_destructive_submit(self):
        self.assertTrue(_dangerous_text("Send", destructive=True))
        self.assertTrue(
            _dangerous_text("Confirm", destructive=True))

    def test_non_english_verbs_gate(self):
        for text in ("Pagar", "Eliminar", "Comprar", "Enviar",
                     "Payer", "Supprimer", "Acheter", "Bezahlen",
                     "Kaufen", "Pagare", "Excluir",
                     "भुगतान करें", "हटाएं", "खरीदें", "भेजें",
                     "支払う", "削除", "購入", "付款", "删除", "购买"):
            self.assertTrue(_dangerous_text(text), text)
            self.assertTrue(
                _dangerous_text(text, destructive=True), text)

    def test_capital_homoglyphs_fold(self):
        self.assertTrue(_dangerous_text("PАY"))
        self.assertTrue(_dangerous_text("DЕLETE"))
        self.assertTrue(matches_d18_words("SЕnd"))
        self.assertTrue(matches_d18_words("DЕlete"))

    def test_benign_text_stays_ungated(self):
        for text in ("Read more", "Next", "Search",
                     "Show details"):
            self.assertFalse(_dangerous_text(text), text)
            self.assertFalse(
                _dangerous_text(text, destructive=True), text)


if __name__ == "__main__":
    unittest.main()
