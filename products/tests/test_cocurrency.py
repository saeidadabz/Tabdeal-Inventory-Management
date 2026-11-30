import threading
from unittest import skipUnless

from django.db import connection
from django.test import TransactionTestCase

from inventory.exceptions import InsufficientStock
from inventory.models import Inventory, InventoryTransaction
from inventory.services import decrease_stock, increase_stock
from products.services import create_product


@skipUnless(connection.vendor == "postgresql", "Row locks need PostgreSQL")
class ConcurrentStockTests(TransactionTestCase):
    def test_no_oversell_under_concurrency(self):
        product = create_product(name="Pen", sku="PEN-1")
        increase_stock(product_id=product.id, quantity=5)

        workers, results = 10, []
        barrier = threading.Barrier(workers)

        def worker():
            try:
                barrier.wait()
                decrease_stock(product_id=product.id, quantity=1)
                results.append("ok")
            except InsufficientStock:
                results.append("insufficient")
            finally:
                connection.close()

        threads = [threading.Thread(target=worker) for _ in range(workers)]
        [t.start() for t in threads]
        [t.join() for t in threads]

        self.assertEqual(results.count("ok"), 5)
        self.assertEqual(results.count("insufficient"), 5)
        self.assertEqual(Inventory.objects.get(product=product).quantity, 0)

        entries = list(InventoryTransaction.objects.order_by("id"))
        self.assertEqual(len(entries), 6)  # 1 IN + 5 OUT
        for prev, cur in zip(entries, entries[1:]):
            self.assertEqual(prev.balance_after, cur.balance_before)
