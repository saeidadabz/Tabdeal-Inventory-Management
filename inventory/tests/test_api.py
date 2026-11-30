from django.contrib.auth import get_user_model
from rest_framework.test import APIClient, APITestCase

from inventory.models import Inventory, InventoryTransaction
from products.services import create_product


class InventoryApiTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="tester", password="pass12345"
        )
        self.client.force_authenticate(self.user)
        self.product = create_product(name="Pen", sku="PEN-1")
        self.stock_url = f"/api/products/{self.product.id}/inventory/"
        self.tx_url = self.stock_url + "transactions/"

    def post_tx(self, payload):
        return self.client.post(self.tx_url, payload, format="json")

    # --- auth ---
    def test_requires_authentication(self):
        anon = APIClient()
        self.assertEqual(anon.get(self.stock_url).status_code, 401)
        self.assertEqual(anon.get(self.tx_url).status_code, 401)
        self.assertEqual(anon.post(self.tx_url, {}, format="json").status_code, 401)

    # --- increase / decrease ---
    def test_new_product_has_zero_stock(self):
        r = self.client.get(self.stock_url)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["quantity"], 0)

    def test_increase_then_decrease(self):
        r = self.post_tx(
            {"transaction_type": "IN", "quantity": 10, "reason": "purchase"}
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual((r.data["balance_before"], r.data["balance_after"]), (0, 10))
        r = self.post_tx({"transaction_type": "OUT", "quantity": 4})
        self.assertEqual(r.status_code, 201)
        self.assertEqual((r.data["balance_before"], r.data["balance_after"]), (10, 6))
        self.assertEqual(self.client.get(self.stock_url).data["quantity"], 6)

    def test_created_by_comes_from_token_not_body(self):
        r = self.post_tx(
            {
                "transaction_type": "IN",
                "quantity": 5,
                "created_by": 999,
                "is_admin": True,
            }
        )
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.data["created_by"], self.user.id)

    # --- negative guard ---
    def test_insufficient_stock_returns_409_with_details(self):
        self.post_tx({"transaction_type": "IN", "quantity": 3})
        r = self.post_tx({"transaction_type": "OUT", "quantity": 5})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.data["error"]["code"], "insufficient_stock")
        self.assertEqual(r.data["error"]["details"], {"available": 3, "requested": 5})
        self.assertEqual(self.client.get(self.stock_url).data["quantity"], 3)
        self.assertEqual(InventoryTransaction.objects.count(), 1)

    # --- invalid input ---
    def test_invalid_payloads_return_400_and_change_nothing(self):
        bad_payloads = [
            {},
            [],
            "text",
            {"transaction_type": "IN"},
            {"quantity": 5},
            {"transaction_type": "XYZ", "quantity": 5},
            {"transaction_type": "in", "quantity": 5},
            {"transaction_type": "IN", "quantity": 0},
            {"transaction_type": "IN", "quantity": -5},
            {"transaction_type": "IN", "quantity": "abc"},
            {"transaction_type": "IN", "quantity": 1.5},
            {"transaction_type": "IN", "quantity": None},
            {"transaction_type": "IN", "quantity": True},
            {"transaction_type": "IN", "quantity": 10**9 + 1},
            {"transaction_type": "IN", "quantity": 1, "reason": "x" * 256},
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                r = self.post_tx(payload)
                self.assertEqual(r.status_code, 400)
                self.assertEqual(r.data["error"]["code"], "validation_error")
        self.assertEqual(InventoryTransaction.objects.count(), 0)
        self.assertEqual(Inventory.objects.get(product=self.product).quantity, 0)

    def test_malformed_json_returns_400(self):
        r = self.client.post(self.tx_url, "{bad", content_type="application/json")
        self.assertEqual(r.status_code, 400)

    # --- product state ---
    def test_unknown_product_returns_404(self):
        for url, method in [
            ("/api/products/999999/inventory/", "get"),
            ("/api/products/999999/inventory/transactions/", "get"),
        ]:
            r = getattr(self.client, method)(url)
            self.assertEqual(r.status_code, 404)
        r = self.client.post(
            "/api/products/999999/inventory/transactions/",
            {"transaction_type": "IN", "quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.data["error"]["code"], "product_not_found")

    # --- history ---
    def test_history_is_newest_first_and_filterable(self):
        self.post_tx({"transaction_type": "IN", "quantity": 10})
        self.post_tx({"transaction_type": "OUT", "quantity": 3})
        r = self.client.get(self.tx_url)
        self.assertEqual(
            [e["transaction_type"] for e in r.data["results"]], ["OUT", "IN"]
        )
        r = self.client.get(self.tx_url + "?transaction_type=IN")
        self.assertEqual(r.data["count"], 1)
        self.assertEqual(self.client.get(self.tx_url + "?transaction_type=XYZ").status_code, 400)

    def test_history_is_scoped_to_product(self):
        other = create_product(name="Pencil", sku="PEN-2")
        self.post_tx({"transaction_type": "IN", "quantity": 10})
        r = self.client.get(f"/api/products/{other.id}/inventory/transactions/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["count"], 0)

    def test_history_is_paginated(self):
        for _ in range(3):
            self.post_tx({"transaction_type": "IN", "quantity": 1})
        r = self.client.get(self.tx_url + "?page_size=2")
        self.assertEqual(r.data["count"], 3)
        self.assertEqual(len(r.data["results"]), 2)
        self.assertIsNotNone(r.data["next"])
