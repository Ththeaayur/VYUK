import datetime
import math
import unittest

from core.app_settings import _words_to_number, parse_dollars
from core.brain.spoken_maths import normalise_spoken, speak_expression
from core.funnel.money_guard import _coerce_amount
from core.number_parse import parse_number
from core.phone_link import _normalize_number
from core.skills_dev_convert import base_convert, epoch_convert
from core.skills_money_growth import discount_stack
from core.skills_money_helpers import _coerce_float, _money, _plain_num
from core.skills_productivity2_convert_query import (
    _add_business_days,
    date_calculator,
    timezone_convert,
)
from core.skills_smart import _UNIT_TABLE, quick_math, unit_convert
from core.skills_smart_convert import _from_roman, _to_roman, split_bill
from core.social_send import normalize_number


class ParseNumberTests(unittest.TestCase):
    def test_locale_grouping_both_conventions_agree(self):
        self.assertEqual(parse_number("1,000.50"), 1000.50)
        self.assertEqual(parse_number("1.000,50"), 1000.50)
        self.assertEqual(parse_number("1,00,000"), 100000.0)
        self.assertEqual(parse_number("1.000.000"), 1000000.0)
        self.assertEqual(parse_number("1 000 000"), 1000000.0)
        self.assertEqual(parse_number("1 000,50"), 1000.50)

    def test_ambiguous_single_comma_refused_not_guessed(self):
        self.assertIsNone(parse_number("1,5"))
        self.assertIsNone(parse_number("12,34"))
        self.assertIsNone(parse_number("1,00"))

    def test_non_finite_and_bool_refused(self):
        for value in ("nan", "inf", "-inf", "Infinity", True, False,
                      float("nan"), float("inf")):
            self.assertIsNone(parse_number(value), repr(value))

    def test_plain_forms_still_parse(self):
        self.assertEqual(parse_number("42"), 42.0)
        self.assertEqual(parse_number("-2.5"), -2.5)
        self.assertEqual(parse_number(".5"), 0.5)
        self.assertEqual(parse_number("1e3"), 1000.0)
        self.assertEqual(parse_number("1_000"), 1000.0)
        self.assertEqual(parse_number(7), 7.0)
        self.assertIsNone(parse_number("_100"))
        self.assertIsNone(parse_number("0x10"))
        self.assertIsNone(parse_number(""))
        self.assertIsNone(parse_number(None))


class MoneyParserTests(unittest.TestCase):
    def test_money_guard_never_silently_misreads_locale(self):
        self.assertEqual(_coerce_amount("1.000,50"), 1000.50)
        self.assertEqual(_coerce_amount("1,000.50"), 1000.50)
        self.assertIsNone(_coerce_amount("1,5"))
        self.assertIsNone(_coerce_amount("nan"))
        self.assertIsNone(_coerce_amount("inf"))
        self.assertEqual(_coerce_amount("₹1,00,000"), 100000.0)

    def test_coerce_float_finite_only(self):
        self.assertIsNone(_coerce_float("nan"))
        self.assertIsNone(_coerce_float(True))
        self.assertEqual(_coerce_float("1,000"), 1000.0)

    def test_parse_dollars_grouped_and_words(self):
        self.assertEqual(parse_dollars("$1,000"), 1000.0)
        self.assertEqual(parse_dollars("ten dollars"), 10.0)
        self.assertIsNone(parse_dollars("nan"))
        self.assertIsNone(parse_dollars("inf"))

    def test_words_to_number_grammar_is_strict(self):
        self.assertEqual(_words_to_number("one hundred five"), 105.0)
        self.assertEqual(_words_to_number("ninety-nine"), 99.0)
        self.assertIsNone(_words_to_number("twenty twenty"))
        self.assertIsNone(_words_to_number("five five"))
        self.assertIsNone(_words_to_number("ten hundred"))

    def test_money_format_round_trip(self):
        for value in (0.0, 0.01, 499.5, 1234.50, 100000.0):
            self.assertEqual(float(_plain_num(value)),
                             round(value, 2))
            self.assertEqual(parse_number(_money(value)),
                             round(value, 2))

    def test_discount_stack_and_split_bill_refuse_nan(self):
        self.assertIn("more than zero", discount_stack("nan", "10"))
        self.assertIn("between 0 and 100",
                      discount_stack(100, "nan"))
        self.assertIn("I need numbers", split_bill("nan", 2, 0))
        self.assertIn("I need numbers", split_bill(100, "nan", 0))
        self.assertIn("500.00 each", split_bill("1,000", 2, 0))


class UnitConvertTests(unittest.TestCase):
    def test_non_finite_bool_and_locale(self):
        for value in ("nan", "inf", True):
            result = unit_convert(value, "km", "mi")
            self.assertEqual(result["kind"], "invalid_number")
        self.assertIn("1000 km", unit_convert("1,000", "km", "mi"))
        self.assertIn("1000.5 km",
                      unit_convert("1.000,50", "km", "mi"))

    def test_below_absolute_zero_refused(self):
        self.assertEqual(
            unit_convert(-500, "c", "f")["kind"], "invalid_number")
        self.assertEqual(
            unit_convert(-1, "k", "c")["kind"], "invalid_number")
        self.assertIn("-459.67", unit_convert(0, "k", "f"))

    def test_every_unit_pair_round_trips(self):
        for units in _UNIT_TABLE.values():
            for source in units:
                for target in units:
                    out = unit_convert(3.7, source, target)
                    value = float(out.split("=")[1].split()[0])
                    back = unit_convert(value, target, source)
                    again = float(back.split("=")[1].split()[0])
                    self.assertAlmostEqual(again, 3.7, places=6)

    def test_reference_factors(self):
        self.assertIn("= 2.54 cm", unit_convert(1, "in", "cm"))
        self.assertIn("= 453.59237 g", unit_convert(1, "lb", "g"))
        self.assertIn("= 212 f", unit_convert(100, "c", "f"))
        self.assertIn("= 1024 MB", unit_convert(1, "GB", "MB"))


class PhoneParserTests(unittest.TestCase):
    def test_unicode_decimal_digits_become_ascii(self):
        self.assertEqual(_normalize_number("९८७६५४३२१०"),
                         "9876543210")
        self.assertEqual(normalize_number("+९१ ९८७६५ ४३२१०"),
                         "919876543210")

    def test_superscripts_are_not_phone_digits(self):
        self.assertIsNone(_normalize_number("²³⁴⁵⁶⁷⁸"))
        self.assertIsNone(normalize_number("²³⁴⁵⁶⁷⁸"))


class DateTimeParserTests(unittest.TestCase):
    def test_business_days_match_brute_force_walk(self):
        def brute(start, count):
            step = 1 if count >= 0 else -1
            cursor, remaining = start, abs(count)
            while remaining:
                cursor += datetime.timedelta(days=step)
                if cursor.weekday() < 5:
                    remaining -= 1
            return cursor

        base = datetime.date(2026, 12, 14)
        for offset in range(14):
            start = base + datetime.timedelta(days=offset)
            for count in range(-20, 21):
                self.assertEqual(
                    _add_business_days(start, count),
                    brute(start, count),
                    f"{start} {count}")

    def test_days_must_be_whole(self):
        self.assertIn("whole number",
                      date_calculator("add_days", "2026-01-31",
                                      days=1.9))
        self.assertIn("whole number",
                      date_calculator("add_days", "2026-01-31",
                                      days=True))
        self.assertIn("2026-02-01",
                      date_calculator("add_days", "2026-01-31",
                                      days=1.0))

    def test_dst_gap_and_ambiguous_are_disclosed(self):
        gap = timezone_convert("2026-03-08T02:30",
                               "America/New_York", "UTC")
        self.assertIn("does not exist", gap)
        ambiguous = timezone_convert("2026-11-01T01:30",
                                     "America/New_York", "UTC")
        self.assertIn("happens twice", ambiguous)
        plain = timezone_convert("2026-06-15T12:00",
                                 "America/New_York", "UTC")
        self.assertNotIn("Note:", plain)

    def test_timezone_am_pm(self):
        self.assertIn("17:30", timezone_convert(
            "5:30 pm", "Asia/Kolkata", "UTC"))
        self.assertIn("isn't a valid time", timezone_convert(
            "13:30 pm", "Asia/Kolkata", "UTC"))


class RoundTripTests(unittest.TestCase):
    def test_roman_round_trip_all(self):
        for number in range(1, 4000):
            self.assertEqual(_from_roman(_to_roman(number)), number)

    def test_spoken_number_round_trip(self):
        for number in (0, 7, 13, 42, 100, 101, 115, 999, 1000,
                       12345, 100000, 1000000):
            spoken = speak_expression(str(number))
            self.assertEqual(normalise_spoken(spoken), str(number))

    def test_base_convert_round_trip(self):
        for base in (2, 8, 16, 36):
            out = base_convert("12345", "decimal", str(base))
            digits = out.split(" is ")[1].split(" in base")[0]
            back = base_convert(digits, str(base), "decimal")
            self.assertIn("12345", back)

    def test_epoch_refuses_non_finite(self):
        self.assertIn("Give me a unix timestamp",
                      epoch_convert(float("nan")))
        self.assertIn("Give me a unix timestamp",
                      epoch_convert(float("inf")))

    def test_quick_math_reference_values(self):
        self.assertIn("= 0.3", quick_math("0.1 + 0.2"))
        self.assertIn("= 1", quick_math("-5 % 3"))
        self.assertTrue(math.isclose(
            float(quick_math("sqrt(2)").split("=")[1]),
            math.sqrt(2), rel_tol=1e-9))


if __name__ == "__main__":
    unittest.main()
