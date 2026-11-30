from django.test import TestCase

from inventory.exceptions import (
    InsufficientStock,
    InvalidQuantity,
    ProductInactive,
    ProductNotFound,
)
from inventory.models import Inventory, InventoryTransaction
from inventory.tests.helpers import decrease_stock, increase_stock
from products.services import create_product
from inventory.services import change_stock


class ChangeStockServiceTests(TestCase):
    def setUp(self):
        self.product = create_product(name="Pen", sku="PEN-1")
        self.pid = self.product.id

    def qty(self):
        return Inventory.objects.get(product_id=self.pid).quantity

    # --- increase / decrease ---
    def test_increase_and_decrease(self):
        increase_stock(product_id=self.pid, quantity=10)
        entry = decrease_stock(product_id=self.pid, quantity=3)
        self.assertEqual((entry.balance_before, entry.balance_after), (10, 7))
        self.assertEqual(self.qty(), 7)

    def test_decrease_to_exactly_zero_is_allowed(self):
        increase_stock(product_id=self.pid, quantity=5)
        decrease_stock(product_id=self.pid, quantity=5)
        self.assertEqual(self.qty(), 0)

    def test_reason_and_user_are_recorded(self):
        user = (
            __import__("django.contrib.auth", fromlist=["get_user_model"])
            .get_user_model()
            .objects.create_user(username="u1", password="pass12345")
        )
        entry = increase_stock(
            product_id=self.pid, quantity=1, reason="purchase", user=user
        )
        self.assertEqual(entry.reason, "purchase")
        self.assertEqual(entry.created_by, user)

    # --- negative guard ---
    def test_cannot_go_negative_and_nothing_is_written(self):
        increase_stock(product_id=self.pid, quantity=5)
        with self.assertRaises(InsufficientStock) as ctx:
            decrease_stock(product_id=self.pid, quantity=6)
        self.assertEqual(ctx.exception.details, {"available": 5, "requested": 6})
        self.assertEqual(self.qty(), 5)
        self.assertEqual(InventoryTransaction.objects.count(), 1)  # only the IN

    def test_decrease_from_empty_stock_fails(self):
        with self.assertRaises(InsufficientStock):
            decrease_stock(product_id=self.pid, quantity=1)
        self.assertEqual(InventoryTransaction.objects.count(), 0)

    # --- history correctness ---
    def test_history_is_a_consistent_chain(self):
        increase_stock(product_id=self.pid, quantity=10)
        decrease_stock(product_id=self.pid, quantity=4)
        increase_stock(product_id=self.pid, quantity=2)
        decrease_stock(product_id=self.pid, quantity=8)

        entries = list(InventoryTransaction.objects.order_by("id"))
        self.assertEqual(len(entries), 4)
        self.assertEqual(entries[0].balance_before, 0)
        for prev, cur in zip(entries, entries[1:]):
            self.assertEqual(prev.balance_after, cur.balance_before)
        self.assertEqual(entries[-1].balance_after, self.qty())
        signed_sum = sum(
            e.quantity if e.transaction_type == "IN" else -e.quantity for e in entries
        )
        self.assertEqual(signed_sum, self.qty())

    def test_failed_operation_leaves_no_trace_in_history(self):
        increase_stock(product_id=self.pid, quantity=3)
        with self.assertRaises(InsufficientStock):
            decrease_stock(product_id=self.pid, quantity=10)
        self.assertEqual(InventoryTransaction.objects.count(), 1)

    # --- invalid input ---
    def test_invalid_quantities_are_rejected_without_side_effects(self):
        for bad in [0, -1, 1.5, "3", None, True, 10**9 + 1]:
            with self.subTest(quantity=bad), self.assertRaises(InvalidQuantity):
                increase_stock(product_id=self.pid, quantity=bad)
        self.assertEqual(InventoryTransaction.objects.count(), 0)
        self.assertEqual(self.qty(), 0)

    def test_negative_quantity_cannot_be_used_to_increase_via_decrease(self):
        increase_stock(product_id=self.pid, quantity=5)
        with self.assertRaises(InvalidQuantity):
            decrease_stock(product_id=self.pid, quantity=-5)
        self.assertEqual(self.qty(), 5)

    def test_unknown_transaction_type_is_a_programming_error(self):
        with self.assertRaises(ValueError):
            change_stock(product_id=self.pid, transaction_type="XYZ", quantity=1)
        self.assertEqual(self.qty(), 0)

    # --- product state ---
    def test_unknown_product(self):
        with self.assertRaises(ProductNotFound):
            increase_stock(product_id=999999, quantity=1)

    def test_inactive_product_is_rejected(self):
        self.product.is_active = False
        self.product.save()
        with self.assertRaises(ProductInactive):
            increase_stock(product_id=self.pid, quantity=1)
        self.assertEqual(InventoryTransaction.objects.count(), 0)

    # --- ledger is append-only ---
    def test_ledger_is_append_only(self):
        entry = increase_stock(product_id=self.pid, quantity=5)
        entry.quantity = 99
        with self.assertRaises(RuntimeError):
            entry.save()
        with self.assertRaises(RuntimeError):
            entry.delete()
        entry.refresh_from_db()
        self.assertEqual(entry.quantity, 5)
