import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class PhoneNotificationsTests(unittest.TestCase):
    def test_open_notifications_refuses_off_windows(self):
        from core import phone_link

        driver = phone_link.WindowsPhoneLinkDriver()
        with mock.patch.object(phone_link.sys, "platform", "linux"):
            ok, detail = driver.open_notifications()
        self.assertFalse(ok)
        self.assertIn("Windows", detail)

    def test_read_phone_notifications_never_raises(self):
        from core import phone_link

        class Boom:
            def open_notifications(self):
                raise RuntimeError()

        result = phone_link.read_phone_notifications(driver=Boom())
        self.assertFalse(result["ok"])
        self.assertTrue(result["detail"].strip())
        self.assertIn("RuntimeError", result["detail"])

    def test_read_phone_notifications_empty_detail_filled(self):
        from core import phone_link

        class Empty:
            def open_notifications(self):
                return False, ""

        result = phone_link.read_phone_notifications(driver=Empty())
        self.assertFalse(result["ok"])
        self.assertTrue(result["detail"].strip())


class ComposeAndDoctorTests(unittest.TestCase):
    def test_compose_song_default_length_is_fast(self):
        from core.skills_creative2_art_music import _render_song

        start = time.monotonic()
        samples, total = _render_song(42, "calm", 24)
        elapsed = time.monotonic() - start
        self.assertGreater(len(samples), 0)
        self.assertGreater(total, 20)
        self.assertLess(elapsed, 8.0)

    def test_compose_song_no_args_writes_wav(self):
        from core.skills_creative2_art_music import compose_song

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"HOME": tmp}):
                with mock.patch(
                        "pathlib.Path.home", return_value=Path(tmp)):
                    out = compose_song()
            self.assertIn("Composed", str(out))
            made = list(Path(tmp).rglob("*.wav"))
            self.assertEqual(len(made), 1)

    def test_doctor_default_subset_excludes_deep_checks(self):
        from core.wave4f_voice_tools import (
            _DOCTOR_DEEP_CHECKS, _DOCTOR_DEFAULT_CHECKS)

        for name in _DOCTOR_DEEP_CHECKS:
            self.assertNotIn(name, _DOCTOR_DEFAULT_CHECKS)
        self.assertIn("check_tool_registry", _DOCTOR_DEFAULT_CHECKS)

    def test_doctor_unknown_long_name_refused_shortly(self):
        from core.wave4f_voice_tools import run_doctor

        out = run_doctor("x" * 500)
        self.assertIn("don't know these doctor checks", out)
        self.assertLess(len(out), 300)


class GrantSiteTests(unittest.TestCase):
    def test_grant_site_500_char_refused_without_browser(self):
        from core.wave4f_voice_tools import grant_site

        out = grant_site("x" * 500)
        self.assertIn("253", out)
        self.assertLess(len(out), 300)

    def test_validate_grantable_rejects_long_and_bad_labels(self):
        from core.browser.site_grants import validate_grantable

        with self.assertRaises(ValueError):
            validate_grantable("x" * 500)
        with self.assertRaises(ValueError):
            validate_grantable("bad site!.com")
        with self.assertRaises(ValueError):
            validate_grantable("a" * 64 + ".com")
        self.assertEqual(validate_grantable("Example.COM"),
                         "example.com")


class LoanAndPasswordTests(unittest.TestCase):
    def test_loan_payment_boundary_refused(self):
        from core.skills_money_growth import loan_payment

        out = loan_payment(1000000.5, 1000000.5, 1000000,
                           "x" * 500)
        self.assertIn("1000 percent", out)

    def test_loan_payment_normal_and_extreme_rate(self):
        from core.skills_money_growth import loan_payment

        out = loan_payment(12000, 12, 12, "USD")
        self.assertIn("Monthly payment: USD1,066.19", out)
        out = loan_payment(1000, 1000, 1200)
        self.assertIn("Monthly payment:", out)
        out = loan_payment(float("inf"), 5, 12)
        self.assertIn("too large", out)
        out = loan_payment(1000, 5, float("nan"))
        self.assertIn("whole number of months", out)

    def test_password_strength_500_chars(self):
        from core.skills_productivity2_convert_query import (
            password_strength)

        out = password_strength("x" * 500)
        self.assertIn("Password strength:", out)
        self.assertIn("excellent", out)
        out = password_strength("aB3!xY9z" * 100)
        self.assertIn("Password strength:", out)


class SpreadsheetTests(unittest.TestCase):
    def test_write_spreadsheet_txt_refused(self):
        from core.proof_chain_tools import write_spreadsheet_handler

        with tempfile.TemporaryDirectory() as tmp:
            dest = str(Path(tmp) / "sample.txt")
            out = write_spreadsheet_handler(
                dest, ["Jan"], [1.5], [1.5])
            self.assertIn(".xlsx", out)
            self.assertIn(".txt", out)
            self.assertFalse(Path(dest).exists())

    def test_write_spreadsheet_no_extension_refused(self):
        from core.proof_chain_tools import write_spreadsheet_handler

        out = write_spreadsheet_handler(
            "budget", ["Jan"], [1.5], [1.5])
        self.assertIn("no extension", out)


class RememberFactSchemaTests(unittest.TestCase):
    def test_category_enum_in_schema(self):
        src = (ROOT / "core" / "funnel"
               / "tools_handlers_pack_core1.py").read_text(
                   encoding="utf-8")
        self.assertIn(
            '"enum": ["learned", "general", "preferences"]', src)


if __name__ == "__main__":
    unittest.main()
