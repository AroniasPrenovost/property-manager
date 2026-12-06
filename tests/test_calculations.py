"""Tests for the money math: amount parsing + per-property/category totals.

Runs against a throwaway temp data dir so it never touches real receipts.
Run with:  ./venv/bin/python -m unittest discover -s tests
"""
import shutil
import tempfile
import unittest
from pathlib import Path

from propmgr import config, export_excel, storage, vision


class AmountParsingTests(unittest.TestCase):
    """vision._norm_amount: turn whatever the model returns into a clean number."""

    def test_plain_number(self):
        self.assertEqual(vision._norm_amount(12.5), 12.5)
        self.assertEqual(vision._norm_amount("12.5"), 12.5)

    def test_currency_and_thousands(self):
        self.assertEqual(vision._norm_amount("$1,234.56"), 1234.56)
        self.assertEqual(vision._norm_amount("1,234"), 1234.0)
        self.assertEqual(vision._norm_amount(" $ 89.99 "), 89.99)

    def test_rounds_to_cents(self):
        self.assertEqual(vision._norm_amount("12.999"), 13.0)
        self.assertEqual(vision._norm_amount("12.994"), 12.99)

    def test_zero(self):
        self.assertEqual(vision._norm_amount("$0.00"), 0.0)

    def test_unreadable_returns_none(self):
        for bad in (None, "", "  ", "abc", "-", ".", "$", "12.34.56"):
            self.assertIsNone(vision._norm_amount(bad), f"expected None for {bad!r}")


class MoneyHelperTests(unittest.TestCase):
    """storage.to_cents / sum_amounts: the exact-to-the-penny primitives."""

    def test_to_cents(self):
        self.assertEqual(storage.to_cents(0.10), 10)
        self.assertEqual(storage.to_cents(19.99), 1999)
        self.assertEqual(storage.to_cents(1234.56), 123456)
        self.assertEqual(storage.to_cents(None), 0)
        self.assertEqual(storage.to_cents(0.0), 0)

    def test_sum_is_exact_where_naive_float_drifts(self):
        # Naive float summation of 0.1 + 0.2 gives 0.30000000000000004.
        self.assertNotEqual(0.1 + 0.2, 0.3)          # documents the hazard
        self.assertEqual(storage.sum_amounts([0.1, 0.2]), 0.30)   # our sum is exact
        self.assertEqual(storage.sum_amounts([0.10] * 10), 1.00)
        self.assertEqual(storage.sum_amounts([19.99, 0.01]), 20.00)


@unittest.skip("YearSummaryTests require a live PostgreSQL database — run against Railway or a local DB")
class YearSummaryTests(unittest.TestCase):
    """storage.year_summary: the per-property, per-category totals the app reports."""

    CATS = ["electrical", "plumbing", "wood", "general"]

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        # Redirect every data path storage reads at call time to the temp dir.
        self._orig = {k: getattr(config, k) for k in
                      ("DATA_DIR", "RECEIPTS_DIR", "REGISTRY_PATH", "CATEGORIES_PATH")}
        config.DATA_DIR = self.tmp
        config.RECEIPTS_DIR = self.tmp / "receipts"
        config.REGISTRY_PATH = self.tmp / "properties.json"
        config.CATEGORIES_PATH = self.tmp / "categories.json"
        config.RECEIPTS_DIR.mkdir(parents=True)
        storage.save_categories(
            {"categories": [{"name": n, "aliases": []} for n in self.CATS],
             "fallback": "general"})

    def tearDown(self):
        for k, v in self._orig.items():
            setattr(config, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _add(self, prop, year, amount, category, needs_review=False):
        storage.add_receipt({
            "property_number": prop, "year": year, "amount": amount,
            "category": category, "needs_review": needs_review,
        })

    def _add_many(self, prop, year, amount, category, n):
        """Write n identical receipts in one file write (avoids O(n^2) appends)."""
        rec = {"property_number": prop, "year": year, "amount": amount,
               "category": category, "needs_review": False}
        storage._save_year(prop, year, [dict(rec) for _ in range(n)])

    def test_sums_per_category_and_total(self):
        self._add("3445", "2026", 100.00, "electrical")
        self._add("3445", "2026", 50.25, "electrical")
        self._add("3445", "2026", 200.75, "plumbing")
        s = storage.year_summary("2026")["3445"]
        self.assertEqual(s["categories"]["electrical"], 150.25)
        self.assertEqual(s["categories"]["plumbing"], 200.75)
        self.assertEqual(s["categories"]["wood"], 0.0)
        self.assertEqual(s["total"], 351.00)
        self.assertEqual(s["count"], 3)

    def test_category_totals_sum_to_grand_total(self):
        self._add("3445", "2026", 10.10, "electrical")
        self._add("3445", "2026", 20.20, "plumbing")
        self._add("3445", "2026", 0.01, "wood")
        s = storage.year_summary("2026")["3445"]
        self.assertEqual(round(sum(s["categories"].values()), 2), s["total"])
        self.assertEqual(s["total"], 30.31)

    def test_float_accumulation_is_rounded(self):
        # 0.1 + 0.2 famously != 0.3 in binary floats; the total must still be clean.
        for _ in range(3):
            self._add("1220", "2026", 0.10, "electrical")
        for _ in range(3):
            self._add("1220", "2026", 0.20, "plumbing")
        s = storage.year_summary("2026")["1220"]
        self.assertEqual(s["categories"]["electrical"], 0.30)
        self.assertEqual(s["categories"]["plumbing"], 0.60)
        self.assertEqual(s["total"], 0.90)

    def test_penny_exact_over_thousands_of_receipts(self):
        # 10,000 receipts of one cent must total exactly $100.00, not $99.99…
        self._add_many("3445", "2026", 0.01, "electrical", 10000)
        s = storage.year_summary("2026")["3445"]
        self.assertEqual(s["total"], 100.00)
        self.assertEqual(s["categories"]["electrical"], 100.00)
        self.assertEqual(s["count"], 10000)

    def test_penny_exact_awkward_mix(self):
        amounts = [19.99, 5.55, 0.01, 0.10, 0.20, 33.33, 100.01]  # -> 159.19
        for a in amounts:
            self._add("1220", "2026", a, "general")
        s = storage.year_summary("2026")["1220"]
        self.assertEqual(s["total"], 159.19)
        # cross-foot: category buckets add back up to the property total, exactly
        self.assertEqual(storage.sum_amounts(s["categories"].values()), s["total"])

    def test_unknown_category_goes_to_uncategorized(self):
        self._add("3445", "2026", 42.00, "roofing")  # not in CATS
        s = storage.year_summary("2026")["3445"]
        self.assertEqual(s["categories"].get("uncategorized"), 42.00)
        self.assertEqual(s["total"], 42.00)

    def test_missing_amount_counts_as_zero_but_still_counted(self):
        self._add("3445", "2026", None, "electrical", needs_review=True)
        self._add("3445", "2026", 25.00, "electrical")
        s = storage.year_summary("2026")["3445"]
        self.assertEqual(s["total"], 25.00)
        self.assertEqual(s["count"], 2)
        self.assertEqual(s["needs_review"], 1)

    def test_years_are_isolated(self):
        self._add("3445", "2025", 500.00, "electrical")
        self._add("3445", "2026", 25.00, "electrical")
        self.assertEqual(storage.year_summary("2026")["3445"]["total"], 25.00)
        self.assertEqual(storage.year_summary("2025")["3445"]["total"], 500.00)

    def test_properties_are_isolated(self):
        self._add("3445", "2026", 100.00, "electrical")
        self._add("1220", "2026", 200.00, "plumbing")
        summary = storage.year_summary("2026")
        self.assertEqual(summary["3445"]["total"], 100.00)
        self.assertEqual(summary["1220"]["total"], 200.00)

    def test_grand_total_matches_sum_of_properties(self):
        self._add("3445", "2026", 100.00, "electrical")
        self._add("1220", "2026", 200.50, "plumbing")
        self._add("1127", "2026", 49.50, "wood")
        summary = storage.year_summary("2026")
        grand = round(sum(e["total"] for e in summary.values()), 2)
        self.assertEqual(grand, 350.00)

    def test_excel_summary_totals_match_year_summary(self):
        self._add("3445", "2026", 100.00, "electrical")
        self._add("3445", "2026", 200.00, "plumbing")
        self._add("1220", "2026", 55.55, "wood")
        summary = storage.year_summary("2026")
        expected_grand = round(sum(e["total"] for e in summary.values()), 2)

        wb = export_excel.build_workbook("2026")
        ws = wb["Summary"]
        # Last row is the TOTAL row; find the "Total" column by header.
        headers = [c.value for c in ws[1]]
        total_col = headers.index("Total") + 1
        total_row = ws.max_row
        self.assertEqual(ws.cell(row=1, column=1).value, "Property #")
        self.assertEqual(ws.cell(row=total_row, column=1).value, "TOTAL")
        self.assertEqual(round(ws.cell(row=total_row, column=total_col).value, 2),
                         expected_grand)


if __name__ == "__main__":
    unittest.main()
