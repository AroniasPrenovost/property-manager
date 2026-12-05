"""Tests for task reminder pure logic: status bucketing and next-due computation.

No database required — exercises only the private helpers exposed on the module.
Run with:  ./venv/bin/python -m unittest discover -s tests
"""
import unittest
from datetime import date, timedelta

from propmgr import storage


class TaskStatusTests(unittest.TestCase):
    """storage._task_status: maps next_due ISO string to urgency bucket."""

    def _status(self, delta_days):
        d = (date.today() + timedelta(days=delta_days)).isoformat()
        return storage._task_status(d)

    def test_overdue(self):
        self.assertEqual(self._status(-1), 'overdue')
        self.assertEqual(self._status(-30), 'overdue')

    def test_due_soon(self):
        self.assertEqual(self._status(0), 'due_soon')
        self.assertEqual(self._status(7), 'due_soon')

    def test_due_month(self):
        self.assertEqual(self._status(8), 'due_month')
        self.assertEqual(self._status(30), 'due_month')

    def test_ok(self):
        self.assertEqual(self._status(31), 'ok')
        self.assertEqual(self._status(365), 'ok')

    def test_bad_string_returns_ok(self):
        self.assertEqual(storage._task_status('not-a-date'), 'ok')
        self.assertEqual(storage._task_status(None), 'ok')


class NextDueDateTests(unittest.TestCase):
    """storage._next_due_date: anchor + interval → next due ISO string."""

    def _due(self, anchor_str, interval):
        return storage._next_due_date(date.fromisoformat(anchor_str), interval)

    def test_weekly(self):
        self.assertEqual(self._due('2026-01-01', 'weekly'), '2026-01-08')

    def test_biweekly(self):
        self.assertEqual(self._due('2026-01-01', 'biweekly'), '2026-01-15')

    def test_monthly(self):
        self.assertEqual(self._due('2026-01-15', 'monthly'), '2026-02-15')

    def test_monthly_month_overflow(self):
        self.assertEqual(self._due('2026-01-31', 'monthly'), '2026-02-28')

    def test_bimonthly(self):
        self.assertEqual(self._due('2026-01-01', 'bimonthly'), '2026-03-01')

    def test_quarterly(self):
        self.assertEqual(self._due('2026-01-01', 'quarterly'), '2026-04-01')

    def test_yearly(self):
        self.assertEqual(self._due('2026-03-15', 'yearly'), '2027-03-15')

    def test_yearly_leap_day(self):
        # Feb 29 on a leap year → Feb 28 on the next non-leap year
        result = self._due('2024-02-29', 'yearly')
        self.assertIn(result, ('2025-02-28', '2025-03-01'))

    def test_unknown_interval_defaults_to_monthly(self):
        self.assertEqual(self._due('2026-06-01', 'unknown'), '2026-07-01')
