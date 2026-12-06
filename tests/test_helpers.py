"""Tests for pure helper functions in storage and webapp.

No database or external services required.
Run with:  ./venv/bin/python -m unittest discover -s tests
"""
import unittest
from datetime import date

from propmgr.storage import _add_months, _next_due_date, format_address
from propmgr.webapp import _parse_aliases, _parse_money


class ParseMoneyTests(unittest.TestCase):
    """webapp._parse_money: form field → float or None."""

    def test_integer_string(self):
        self.assertEqual(_parse_money("100"), 100.0)

    def test_decimal_string(self):
        self.assertEqual(_parse_money("19.99"), 19.99)

    def test_blank_returns_none(self):
        self.assertIsNone(_parse_money(""))
        self.assertIsNone(_parse_money(None))
        self.assertIsNone(_parse_money("   "))

    def test_non_numeric_returns_none(self):
        self.assertIsNone(_parse_money("abc"))
        self.assertIsNone(_parse_money("$100"))

    def test_zero(self):
        self.assertEqual(_parse_money("0"), 0.0)
        self.assertEqual(_parse_money("0.00"), 0.0)


class ParseAliasesTests(unittest.TestCase):
    """webapp._parse_aliases: comma/newline field → clean list of strings."""

    def test_comma_separated(self):
        self.assertEqual(_parse_aliases("a, b, c"), ["a", "b", "c"])

    def test_newline_separated(self):
        self.assertEqual(_parse_aliases("a\nb\nc"), ["a", "b", "c"])

    def test_mixed_separators(self):
        self.assertEqual(_parse_aliases("a,b\nc"), ["a", "b", "c"])

    def test_strips_whitespace(self):
        self.assertEqual(_parse_aliases("  foo  ,  bar  "), ["foo", "bar"])

    def test_empty_string_returns_empty_list(self):
        self.assertEqual(_parse_aliases(""), [])
        self.assertEqual(_parse_aliases(None), [])

    def test_trailing_commas_ignored(self):
        self.assertEqual(_parse_aliases("a,,b,"), ["a", "b"])


class FormatAddressTests(unittest.TestCase):
    """storage.format_address: dict of address fields → display string."""

    def test_full_address(self):
        entry = {"address": "123 Main St", "city": "Tacoma", "state": "WA", "zip": "98406"}
        self.assertEqual(format_address(entry), "123 Main St, Tacoma WA 98406")

    def test_no_city_state_zip(self):
        entry = {"address": "123 Main St"}
        self.assertEqual(format_address(entry), "123 Main St")

    def test_missing_zip(self):
        entry = {"address": "123 Main St", "city": "Tacoma", "state": "WA"}
        self.assertEqual(format_address(entry), "123 Main St, Tacoma WA")

    def test_empty_dict_returns_empty_string(self):
        self.assertEqual(format_address({}), "")

    def test_city_only(self):
        entry = {"city": "Tacoma"}
        self.assertEqual(format_address(entry), "Tacoma")


class AddMonthsTests(unittest.TestCase):
    """storage._add_months: date arithmetic that handles month-end clamping."""

    def test_simple_advance(self):
        self.assertEqual(_add_months(date(2024, 1, 15), 1), date(2024, 2, 15))

    def test_cross_year(self):
        self.assertEqual(_add_months(date(2024, 11, 10), 3), date(2025, 2, 10))

    def test_month_end_clamp_jan31(self):
        # Jan 31 + 1 month → Feb 28/29, never Mar 2 or 3
        result = _add_months(date(2024, 1, 31), 1)
        self.assertEqual(result, date(2024, 2, 29))  # 2024 is a leap year

    def test_month_end_clamp_non_leap(self):
        result = _add_months(date(2023, 1, 31), 1)
        self.assertEqual(result, date(2023, 2, 28))

    def test_twelve_months_is_one_year(self):
        self.assertEqual(_add_months(date(2024, 3, 15), 12), date(2025, 3, 15))


class NextDueDateTests(unittest.TestCase):
    """storage._next_due_date: returns next ISO date string per interval."""

    BASE = date(2024, 6, 15)

    def test_weekly(self):
        self.assertEqual(_next_due_date(self.BASE, "weekly"), "2024-06-22")

    def test_biweekly(self):
        self.assertEqual(_next_due_date(self.BASE, "biweekly"), "2024-06-29")

    def test_monthly(self):
        self.assertEqual(_next_due_date(self.BASE, "monthly"), "2024-07-15")

    def test_bimonthly(self):
        self.assertEqual(_next_due_date(self.BASE, "bimonthly"), "2024-08-15")

    def test_quarterly(self):
        self.assertEqual(_next_due_date(self.BASE, "quarterly"), "2024-09-15")

    def test_yearly(self):
        self.assertEqual(_next_due_date(self.BASE, "yearly"), "2025-06-15")

    def test_yearly_leap_day_clamps(self):
        # Feb 29 in a leap year → Feb 28 the next (non-leap) year
        self.assertEqual(_next_due_date(date(2024, 2, 29), "yearly"), "2025-02-28")

    def test_unknown_interval_defaults_to_monthly(self):
        self.assertEqual(_next_due_date(self.BASE, "bogus"), "2024-07-15")


if __name__ == "__main__":
    unittest.main()
