from django.core.cache import cache

from config.test_utils import ShopTestCase
from carts.models import Cart, CartItem
from products.models import Category


class VisibilityTests(ShopTestCase):
    def setUp(self):
        super().setUp()
        self.hidden = self.make_product("Ghost", is_active=False)
        self.closed = Category.objects.create(
            name="Closed", slug="closed", is_active=False
        )
        self.orphan = self.make_product("Orphan", category=self.closed)

    def names(self, url="/api/products/"):
        return {p["name"] for p in self.client.get(url).json()["results"]}

    def test_anonymous_and_customers_see_only_visible_products(self):
        for user in (None, self.customer):
            self.client.force_authenticate(user)
            cache.clear()
            self.assertEqual(self.names(), {"Lamp"})
            for product in (self.hidden, self.orphan):
                response = self.client.get(f"/api/products/{product.pk}/")
                self.assertEqual(response.status_code, 404)

    def test_search_and_filters_cannot_reveal_hidden_products(self):
        for query in (
            "?search=Ghost",
            "?is_active=false",
            f"?category={self.closed.pk}",
        ):
            self.assertEqual(self.names(f"/api/products/{query}"), set())

    def test_staff_see_everything(self):
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.names(), {"Lamp", "Ghost", "Orphan"})
        response = self.client.get(f"/api/products/{self.hidden.pk}/")
        self.assertEqual(response.status_code, 200)

    def test_inactive_categories_are_hidden(self):
        listed = self.client.get("/api/categories/").json()["results"]
        self.assertEqual([c["name"] for c in listed], ["Home"])
        detail = f"/api/categories/{self.closed.pk}/"
        self.assertEqual(self.client.get(detail).status_code, 404)
        self.client.force_authenticate(self.staff)
        self.assertEqual(self.client.get(detail).status_code, 200)

    def test_cached_staff_response_is_never_served_to_the_public(self):
        login = self.client.post(
            "/api/accounts/token/",
            {"username": "boss", "password": "Sup3r-secret-pass!"},
        )
        token = f"Bearer {login.json()['access']}"
        staff = self.client.get("/api/products/", HTTP_AUTHORIZATION=token)
        self.assertEqual(staff.json()["count"], 3)
        self.assertEqual(self.client.get("/api/products/").json()["count"], 1)

    def test_hidden_products_cannot_be_bought(self):
        self.client.force_authenticate(self.customer)
        response = self.client.post(
            "/api/cart/items/",
            {"product_id": self.orphan.pk, "quantity": 1},
        )
        self.assertEqual(response.status_code, 404)

        cart = Cart.objects.create(user=self.customer)
        CartItem.objects.create(cart=cart, product=self.orphan, quantity=1)
        response = self.client.post(
            "/api/orders/checkout/",
            {"shipping_address": "Jimma", "shipping_phone": "+251900000000"},
        )
        self.assertEqual(response.status_code, 400)
