import datetime
import os
import tempfile
import unittest

from core.brain import proof_chains as pc
from core.desktop import document_convert as dc
from core.proof_chain_tools import write_spreadsheet_handler
from core.skills_files6_csv import (
    csv_column_stats,
    csv_preview,
    csv_query,
)


def _workbook(tmp, name, build):
    from openpyxl import Workbook
    wb = Workbook()
    build(wb)
    path = os.path.join(tmp, name)
    wb.save(path)
    return path


class XlsxReaderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_formula_without_cached_value_is_shown_not_blank(self):
        def build(wb):
            ws = wb.active
            ws.append(["Month", "Total"])
            ws.append(["Jan", "=SUM(B2:B2)"])
        result = dc.convert(_workbook(self.tmp, "f.xlsx", build))
        self.assertTrue(result["ok"], result["reason"])
        self.assertIn("=SUM(B2:B2) (not calculated)",
                      result["markdown"])
        self.assertIn("no calculated value", result["markdown"])

    def test_percent_date_bool_currency_rendering(self):
        def build(wb):
            ws = wb.active
            ws.append(["Rate", "When", "Flag", "Price"])
            ws["A2"] = 0.5
            ws["A2"].number_format = "0%"
            ws["B2"] = datetime.datetime(2026, 1, 5)
            ws["C2"] = True
            ws["D2"] = 1234.5
            ws["D2"].number_format = '"$"#,##0.00'
        result = dc.convert(_workbook(self.tmp, "t.xlsx", build))
        self.assertIn("| 50% | 2026-01-05 | TRUE | $1,234.50 |",
                      result["markdown"])

    def test_hidden_sheets_are_named_hidden(self):
        def build(wb):
            ws = wb.active
            ws.title = "Visible"
            ws.append(["a", 1])
            secret = wb.create_sheet("Secret")
            secret.append(["pin", 1234])
            secret.sheet_state = "veryHidden"
        result = dc.convert(_workbook(self.tmp, "h.xlsx", build))
        self.assertIn("## Secret (veryHidden sheet)",
                      result["markdown"])

    def test_sparse_far_cell_does_not_hang_and_truncates(self):
        def build(wb):
            ws = wb.active
            ws["A1"] = "h"
            ws["XFD1048576"] = "far"
        result = dc.convert(_workbook(self.tmp, "s.xlsx", build))
        self.assertTrue(result["ok"], result["reason"])
        self.assertIn("Truncated: this sheet spans 1048576 rows",
                      result["markdown"])
        self.assertLess(len(result["markdown"]), 100000)

    def test_huge_sheet_rows_capped_with_note(self):
        def build(wb):
            ws = wb.active
            for i in range(2500):
                ws.append([i, "x" * 20])
        result = dc.convert(_workbook(self.tmp, "big.xlsx", build))
        self.assertIn("Truncated", result["markdown"])
        self.assertIn("| 1999 |", result["markdown"])
        self.assertNotIn("| 2499 |", result["markdown"])

    def test_long_cell_capped(self):
        def build(wb):
            ws = wb.active
            ws.append(["h"])
            ws.append(["y" * 5000])
        result = dc.convert(_workbook(self.tmp, "long.xlsx", build))
        self.assertNotIn("y" * 2000, result["markdown"])
        self.assertIn("…", result["markdown"])


class CsvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def _csv(self, name, data, mode="w", **kwargs):
        path = os.path.join(self.tmp, name)
        with open(path, mode, **kwargs) as handle:
            handle.write(data)
        return path

    def test_decimal_comma_stats(self):
        path = self._csv("semi.csv", "name;amount\nJan;1,5\nFeb;2,5\n")
        out = csv_column_stats(path, "amount")
        self.assertIn("is numeric", out)
        self.assertIn("total 4", out)

    def test_european_thousands_stats(self):
        path = self._csv(
            "euro.csv", "name;amount\nJan;1.234,56\nFeb;2.000,00\n")
        out = csv_column_stats(path, "amount")
        self.assertIn("total 3234.56", out)

    def test_thousands_and_percent_and_currency_stats(self):
        path = self._csv("money.csv", 'v\n"1,000"\n"2,000"\n')
        self.assertIn("total 3000", csv_column_stats(path, "v"))
        path = self._csv("pct.csv", "v\n50%\n60%\n")
        out = csv_column_stats(path, "v")
        self.assertIn("in percent", out)
        self.assertIn("mean 55", out)
        path = self._csv("cur.csv", 'v\n"$1,200"\n$300\n')
        self.assertIn("total 1500", csv_column_stats(path, "v"))

    def test_nan_inf_left_out_and_named(self):
        path = self._csv("nan.csv", "v\n1\nnan\ninf\n3\n")
        out = csv_column_stats(path, "v")
        self.assertIn("total 4", out)
        self.assertIn("2 value(s) in the column are not numbers", out)
        self.assertNotIn("failed", out)

    def test_duplicate_headers_ambiguous(self):
        path = self._csv("dup.csv", "amount,amount\n1,100\n")
        self.assertIn("2 columns called 'amount'",
                      csv_column_stats(path, "amount"))
        self.assertIn("duplicate column name",
                      csv_preview(path))

    def test_utf16_and_latin1(self):
        path = self._csv("u.csv", "name,amount\nJan,5\n".encode(
            "utf-16"), "wb")
        out = csv_preview(path)
        self.assertIn("Jan", out)
        self.assertIn("1 rows", out)
        path = self._csv("l.csv", "name,city\nJan,caf\xe9\n".encode(
            "latin-1"), "wb")
        out = csv_preview(path)
        self.assertIn("café", out)
        self.assertIn("Latin-1", out)

    def test_big_field_and_nul(self):
        path = self._csv("big.csv", "a,b\n" + "x" * 200000 + ",1\n")
        out = csv_preview(path)
        self.assertNotIn("couldn't be parsed", out)
        path = self._csv("nul.csv", b"a,b\nx\x00y,1\n", "wb")
        out = csv_preview(path)
        self.assertNotIn("\x00", out)

    def test_query_still_works(self):
        path = self._csv("q.csv", "name,amount\nJan,5\nFeb,5\n")
        self.assertIn("2 row(s)", csv_query(path, "amount", "5"))


class WriterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_empty_model_refused(self):
        with self.assertRaises(ValueError):
            pc.build_budget_model([], [], [])

    def test_huge_int_refused_plainly(self):
        with self.assertRaises(ValueError):
            pc.build_budget_model(["Jan"], [10 ** 400], [1])
        out = write_spreadsheet_handler(
            os.path.join(self.tmp, "h.xlsx"), ["Jan"], [10 ** 400],
            [1])
        self.assertIn("numbers I can read", out)

    def test_string_shapes_refused(self):
        out = write_spreadsheet_handler(
            os.path.join(self.tmp, "s.xlsx"), "Jan", [100], [1])
        self.assertIn("must each be a list", out)
        out = write_spreadsheet_handler(
            os.path.join(self.tmp, "s.xlsx"), ["Jan"], "100", [1])
        self.assertIn("must each be a list", out)

    def test_comma_grouped_string_amount_accepted(self):
        out = write_spreadsheet_handler(
            os.path.join(self.tmp, "c.xlsx"), ["Jan"], ["1,000"],
            [1])
        self.assertIn("total income 1,000", out)

    def test_money_format_and_overwrite_disclosed(self):
        path = os.path.join(self.tmp, "m.xlsx")
        out = write_spreadsheet_handler(path, ["Jan"], [1234567.89],
                                        [0])
        self.assertIn("1 month", out)
        self.assertIn("1,234,567.89", out)
        self.assertNotIn("e+06", out)
        out = write_spreadsheet_handler(path, ["Feb"], [5], [1])
        self.assertIn("replacing the file that was already there",
                      out)

    def test_totals_overflow_refused(self):
        with self.assertRaises(ValueError):
            pc.build_budget_model(["A", "B"], [1e308, 1e308],
                                  [0, 0])

    def test_verify_large_total_relative_tolerance(self):
        model = pc.build_budget_model(["Jan"], [123456789.0], [0])
        problems = pc.verify_workbook(
            "unused", model,
            {"total_income": 123456789.01,
             "total_outgoings": 0,
             "closing_balance": 123456789.01})
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()
