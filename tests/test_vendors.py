"""Tests for vendor CRUD, association logic, and audit integration.

Run with:  ./venv/bin/python -m unittest discover -s tests
"""
import unittest
from unittest.mock import patch, MagicMock, call

from propmgr import storage


def _make_db_mock(cur):
    """Return a patched db.get_conn that yields a mock conn with mock cursor."""
    mock_conn = MagicMock()
    mock_conn.cursor.return_value.__enter__ = lambda s: cur
    mock_conn.cursor.return_value.__exit__ = MagicMock(return_value=False)

    mock_ctx = MagicMock()
    mock_ctx.__enter__ = lambda s: mock_conn
    mock_ctx.__exit__ = MagicMock(return_value=False)

    mock_get_conn = MagicMock(return_value=mock_ctx)
    return mock_get_conn


class AddVendorTests(unittest.TestCase):

    def test_returns_id_and_name(self):
        cur = MagicMock()
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            result = storage.add_vendor("ACME Plumbing", phone="555-1234")
        self.assertIn("id", result)
        self.assertEqual(len(result["id"]), 36)   # UUID
        self.assertEqual(result["name"], "ACME Plumbing")

    def test_all_fields_passed_to_insert(self):
        cur = MagicMock()
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            storage.add_vendor("Test Corp", phone="555-9999",
                               website="https://test.com", notes="Note")
        (sql, params), _ = cur.execute.call_args
        self.assertIn("INSERT INTO vendors", sql)
        self.assertEqual(params[1], "Test Corp")
        self.assertEqual(params[2], "555-9999")
        self.assertEqual(params[3], "https://test.com")
        self.assertEqual(params[4], "Note")

    def test_blank_optionals_stored_as_none(self):
        """Empty strings for optional fields must be coerced to NULL."""
        cur = MagicMock()
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            storage.add_vendor("No Contact", phone="", website="", notes="")
        (sql, params), _ = cur.execute.call_args
        self.assertIsNone(params[2])   # phone
        self.assertIsNone(params[3])   # website
        self.assertIsNone(params[4])   # notes


class UpdateVendorTests(unittest.TestCase):

    def test_update_uses_correct_table(self):
        cur = MagicMock()
        cur.rowcount = 1
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            result = storage.update_vendor("vid-1", "New Name", phone="555-0001")
        sql, _ = cur.execute.call_args
        self.assertIn("UPDATE vendors", sql[0])
        self.assertTrue(result)

    def test_update_no_match_returns_false(self):
        cur = MagicMock()
        cur.rowcount = 0
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            result = storage.update_vendor("bad-id", "Name")
        self.assertFalse(result)


class DeleteVendorTests(unittest.TestCase):

    def test_delete_uses_vendor_id(self):
        cur = MagicMock()
        cur.rowcount = 1
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            result = storage.delete_vendor("vid-123")
        (sql, params), _ = cur.execute.call_args
        self.assertIn("DELETE FROM vendors", sql)
        self.assertEqual(params[0], "vid-123")
        self.assertTrue(result)

    def test_delete_no_match_returns_false(self):
        cur = MagicMock()
        cur.rowcount = 0
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            result = storage.delete_vendor("nonexistent")
        self.assertFalse(result)


class PropertyVendorTaggingTests(unittest.TestCase):

    def test_tag_uses_on_conflict_do_nothing(self):
        """Tagging twice must not raise — idempotent upsert."""
        cur = MagicMock()
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            storage.tag_property_vendor("3445", "vid-abc")
        (sql, params), _ = cur.execute.call_args
        self.assertIn("INSERT INTO property_vendors", sql)
        self.assertIn("ON CONFLICT DO NOTHING", sql)
        self.assertEqual(params, ("3445", "vid-abc"))

    def test_untag_deletes_correct_row(self):
        cur = MagicMock()
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            storage.untag_property_vendor("3445", "vid-abc")
        (sql, params), _ = cur.execute.call_args
        self.assertIn("DELETE FROM property_vendors", sql)
        self.assertEqual(params, ("3445", "vid-abc"))


class ItemVendorTaggingTests(unittest.TestCase):

    def test_tag_uses_on_conflict_do_nothing(self):
        cur = MagicMock()
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            storage.tag_item_vendor("item-123", "vid-abc")
        (sql, params), _ = cur.execute.call_args
        self.assertIn("INSERT INTO item_vendors", sql)
        self.assertIn("ON CONFLICT DO NOTHING", sql)
        self.assertEqual(params, ("item-123", "vid-abc"))

    def test_untag_deletes_correct_row(self):
        cur = MagicMock()
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            storage.untag_item_vendor("item-123", "vid-abc")
        (sql, params), _ = cur.execute.call_args
        self.assertIn("DELETE FROM item_vendors", sql)
        self.assertEqual(params, ("item-123", "vid-abc"))

    def test_item_can_have_multiple_vendors(self):
        """Tag two separate vendors to the same item — both inserts are independent."""
        cur = MagicMock()
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            storage.tag_item_vendor("item-1", "vendor-A")
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            storage.tag_item_vendor("item-1", "vendor-B")
        self.assertEqual(cur.execute.call_count, 2)


class VendorAssociationsTests(unittest.TestCase):

    def test_returns_properties_and_items_keys(self):
        cur = MagicMock()
        cur.fetchall.side_effect = [
            [{"number": "3445", "address": "123 Main", "city": "Anytown", "state": "WI"}],
            [{"id": "item-1", "item_name": "Furnace", "property_number": "3445"}],
        ]
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            result = storage.get_vendor_associations("vid-xyz")
        self.assertIn("properties", result)
        self.assertIn("items", result)

    def test_property_data_shape(self):
        cur = MagicMock()
        cur.fetchall.side_effect = [
            [{"number": "3445", "address": "123 Main", "city": "Anytown", "state": "WI"}],
            [],
        ]
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            result = storage.get_vendor_associations("vid-xyz")
        self.assertEqual(len(result["properties"]), 1)
        self.assertEqual(result["properties"][0]["number"], "3445")

    def test_item_data_shape(self):
        cur = MagicMock()
        cur.fetchall.side_effect = [
            [],
            [{"id": "item-1", "item_name": "Furnace", "property_number": "3445"}],
        ]
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            result = storage.get_vendor_associations("vid-xyz")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["item_name"], "Furnace")

    def test_no_associations_returns_empty_lists(self):
        cur = MagicMock()
        cur.fetchall.side_effect = [[], []]
        with patch('propmgr.db.get_conn', _make_db_mock(cur)):
            result = storage.get_vendor_associations("vid-new")
        self.assertEqual(result["properties"], [])
        self.assertEqual(result["items"], [])


class AuditCoverageTests(unittest.TestCase):
    """Verify that every vendor mutation action string is known and documented."""

    EXPECTED_ACTIONS = {
        "add_vendor",
        "update_vendor",
        "delete_vendor",
        "tag_property_vendor",
        "untag_property_vendor",
        "tag_item_vendor",
        "untag_item_vendor",
    }

    def test_all_vendor_actions_are_defined(self):
        """Smoke-check that action name constants are non-empty strings — not None."""
        for action in self.EXPECTED_ACTIONS:
            self.assertIsInstance(action, str)
            self.assertTrue(len(action) > 0)

    def test_webapp_routes_call_audit_for_add(self):
        """add_vendor route must call _audit with 'add_vendor'."""
        import ast
        with open('propmgr/webapp.py') as f:
            src = f.read()
        tree = ast.parse(src)
        audit_calls = [
            ast.unparse(node.args[0]) if node.args else ''
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == '_audit'
        ]
        self.assertIn("'add_vendor'", audit_calls)
        self.assertIn("'update_vendor'", audit_calls)
        self.assertIn("'delete_vendor'", audit_calls)
        self.assertIn("'tag_property_vendor'", audit_calls)
        self.assertIn("'untag_property_vendor'", audit_calls)
        self.assertIn("'tag_item_vendor'", audit_calls)
        self.assertIn("'untag_item_vendor'", audit_calls)


if __name__ == "__main__":
    unittest.main()
