from django.contrib.auth import get_user_model
from rest_framework.test import APIClient, APITestCase

from inventory.models import Inventory
from products.models import Product


class ProductApiTests(APITestCase):
    url = "/api/products"

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="tester", password="pass12345"
        )
        self.client.force_authenticate(self.user)

    def create(self, **overrides):
        payload = {"name": "Pen", "sku": "PEN-1", **overrides}
        return self.client.post(self.url, payload, format="json")

    # --- auth & error shape ---
    def test_requires_authentication_and_uses_unified_error_shape(self):
        r = APIClient().get(self.url)
        self.assertEqual(r.status_code, 401)
        self.assertEqual(set(r.data["error"]), {"code", "message", "details"})

    # --- create ---
    def test_create_product_also_creates_zero_inventory(self):
        r = self.create()
        self.assertEqual(r.status_code, 201)
        inv = Inventory.objects.get(product_id=r.data["id"])
        self.assertEqual(inv.quantity, 0)

    def test_invalid_payloads_return_400_and_create_nothing(self):
        bad_payloads = [
            {},
            [],
            "text",
            {"sku": "A1"},  # name missing
            {"name": "Pen"},  # sku missing
            {"name": "   ", "sku": "A1"},  # blank name
            {"name": "Pen", "sku": "   "},  # blank sku
            {"name": "Pen", "sku": "x" * 65},  # too long
            {"name": "Pen", "sku": {"a": 1}},  # wrong type
        ]
        for payload in bad_payloads:
            with self.subTest(payload=payload):
                r = self.client.post(self.url, payload, format="json")
                self.assertEqual(r.status_code, 400)
        self.assertEqual(Product.objects.count(), 0)
        self.assertEqual(Inventory.objects.count(), 0)

    def test_malformed_json_returns_400(self):
        r = self.client.post(self.url, "{bad json", content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.data["error"]["code"], "parse_error")

    # --- read / update ---
    def test_list_supports_search_and_pagination_shape(self):
        self.create(name="Blue Pen", sku="PEN-1")
        self.create(name="Notebook", sku="NB-1")
        r = self.client.get(self.url + "?search=pen")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["count"], 1)
        self.assertEqual(r.data["results"][0]["sku"], "PEN-1")

    def test_patch_updates_name_and_deactivates(self):
        pid = self.create().data["id"]
        r = self.client.patch(
            f"{self.url}/{pid}", {"name": "Gel Pen", "is_active": False}, format="json"
        )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.data["name"], "Gel Pen")
        self.assertFalse(r.data["is_active"])

    def test_retrieve_unknown_product_returns_404(self):
        r = self.client.get(f"{self.url}/999999")
        self.assertEqual(r.status_code, 404)
        self.assertEqual(r.data["error"]["code"], "not_found")
