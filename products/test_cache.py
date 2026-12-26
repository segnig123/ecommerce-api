from unittest.mock import patch

from django.core.cache import cache

from config.test_utils import ShopTestCase
from products.cache import GENERATION_KEY


class CacheInvalidationTests(ShopTestCase):
    def listed(self):
        return self.client.get("/api/products/").json()["results"]

    def assert_invalidates(self, action):
        before = cache.get(GENERATION_KEY, 0)
        with self.captureOnCommitCallbacks(execute=True):
            action()
        self.assertNotEqual(cache.get(GENERATION_KEY, 0), before)

    def test_list_is_cached_until_something_changes(self):
        self.listed()
        with self.assertNumQueries(0):
            self.listed()

    def test_create_update_delete_invalidate(self):
        """Model signals cover both the API and Django admin."""
        self.listed()
        self.assert_invalidates(lambda: self.make_product("Chair"))
        self.assertEqual(len(self.listed()), 2)

        self.product.price = 12
        self.assert_invalidates(self.product.save)
        self.assertIn("12.00", [p["price"] for p in self.listed()])

        self.assert_invalidates(self.product.delete)
        self.assertEqual(len(self.listed()), 1)

    def test_category_change_invalidates(self):
        self.category.is_active = False
        self.assert_invalidates(self.category.save)

    def test_checkout_and_cancellation_refresh_stock(self):
        self.client.force_authenticate(self.customer)
        self.client.post(
            "/api/cart/items/",
            {"product_id": self.product.pk, "quantity": 2},
        )
        self.assertEqual(self.listed()[0]["stock_quantity"], 5)

        with self.captureOnCommitCallbacks(execute=True):
            order = self.client.post(
                "/api/orders/checkout/",
                {"shipping_address": "Jimma", "shipping_phone": "+251900000000"},
            ).json()
        self.assertEqual(self.listed()[0]["stock_quantity"], 3)

        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(f"/api/orders/{order['id']}/cancel/")
        self.assertEqual(self.listed()[0]["stock_quantity"], 5)

    def test_invalidation_does_not_flush_other_keys(self):
        cache.set("throttle_probe", 1)
        with patch.object(cache, "clear") as clear:
            self.assert_invalidates(self.product.save)
        clear.assert_not_called()
        self.assertEqual(cache.get("throttle_probe"), 1)

    def test_browsers_are_told_to_revalidate(self):
        response = self.client.get("/api/products/")
        self.assertEqual(response["Cache-Control"], "private, no-cache")
