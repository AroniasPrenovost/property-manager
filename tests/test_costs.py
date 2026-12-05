"""Tests for item cost aggregation logic.

Exercises the pure computation that happens in property_items_tab:
  service_cost_total = sum of service record costs
  total_cost         = purchase cost + service total

No database required.
Run with:  ./venv/bin/python -m unittest discover -s tests
"""
import unittest


def _compute_item_costs(item):
    """Mirrors the aggregation in property_items_tab route."""
    svc_total = sum(float(s["cost"] or 0) for s in item.get("service", []))
    purchase  = float(item.get("cost") or 0)
    item["service_cost_total"] = svc_total if svc_total else None
    item["total_cost"]         = (purchase + svc_total) or None
    return item


class ItemCostTotalTests(unittest.TestCase):

    def test_purchase_only(self):
        item = _compute_item_costs({"cost": 1200.00, "service": []})
        self.assertEqual(item["total_cost"], 1200.0)
        self.assertIsNone(item["service_cost_total"])

    def test_service_only(self):
        item = _compute_item_costs({
            "cost": None,
            "service": [{"cost": 150.0}, {"cost": 75.0}],
        })
        self.assertEqual(item["service_cost_total"], 225.0)
        self.assertEqual(item["total_cost"], 225.0)

    def test_purchase_plus_service(self):
        item = _compute_item_costs({
            "cost": 500.0,
            "service": [{"cost": 100.0}, {"cost": 50.0}],
        })
        self.assertEqual(item["service_cost_total"], 150.0)
        self.assertEqual(item["total_cost"], 650.0)

    def test_null_service_costs_treated_as_zero(self):
        item = _compute_item_costs({
            "cost": 300.0,
            "service": [{"cost": None}, {"cost": 80.0}, {"cost": None}],
        })
        self.assertEqual(item["service_cost_total"], 80.0)
        self.assertEqual(item["total_cost"], 380.0)

    def test_no_costs_anywhere_gives_none(self):
        item = _compute_item_costs({
            "cost": None,
            "service": [{"cost": None}],
        })
        self.assertIsNone(item["total_cost"])
        self.assertIsNone(item["service_cost_total"])

    def test_zero_purchase_with_service(self):
        item = _compute_item_costs({
            "cost": 0,
            "service": [{"cost": 200.0}],
        })
        self.assertEqual(item["total_cost"], 200.0)
        self.assertEqual(item["service_cost_total"], 200.0)

    def test_no_service_key(self):
        item = _compute_item_costs({"cost": 999.0})
        self.assertEqual(item["total_cost"], 999.0)
        self.assertIsNone(item["service_cost_total"])
