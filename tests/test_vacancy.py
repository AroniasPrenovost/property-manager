"""Tests for vacancy period duration calculation.

Run with:  ./venv/bin/python -m unittest discover -s tests
"""
import unittest
from propmgr.storage import vacancy_duration_days


class VacancyDurationTests(unittest.TestCase):

    def test_known_range(self):
        self.assertEqual(vacancy_duration_days("2024-01-01", "2024-01-31"), 30)

    def test_same_day_is_zero(self):
        self.assertEqual(vacancy_duration_days("2024-06-15", "2024-06-15"), 0)

    def test_full_year(self):
        self.assertEqual(vacancy_duration_days("2023-01-01", "2024-01-01"), 365)

    def test_leap_year(self):
        # 2024 is a leap year — Feb has 29 days
        self.assertEqual(vacancy_duration_days("2024-02-01", "2024-03-01"), 29)

    def test_ongoing_returns_non_negative(self):
        # end_date=None means ongoing; result depends on today, just check it's >= 0
        result = vacancy_duration_days("2000-01-01", None)
        self.assertGreaterEqual(result, 0)

    def test_bad_start_date_returns_none(self):
        self.assertIsNone(vacancy_duration_days("not-a-date", "2024-01-01"))

    def test_bad_end_date_returns_none(self):
        self.assertIsNone(vacancy_duration_days("2024-01-01", "not-a-date"))

    def test_none_start_returns_none(self):
        self.assertIsNone(vacancy_duration_days(None, "2024-01-01"))

    def test_negative_clamped_to_zero(self):
        # end before start — should not return negative
        self.assertEqual(vacancy_duration_days("2024-06-01", "2024-01-01"), 0)


if __name__ == "__main__":
    unittest.main()
