from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.test import APITestCase

from products.models import Category, Product

PASSWORD = "Sup3r-secret-pass!"


class ShopTestCase(APITestCase):
    def setUp(self):
        cache.clear()
        User = get_user_model()
        self.customer = User.objects.create_user(
            "buyer", "buyer@example.com", PASSWORD
        )
        self.staff = User.objects.create_user(
            "boss", "boss@example.com", PASSWORD, is_staff=True
        )
        self.category = Category.objects.create(name="Home", slug="home")
        self.product = self.make_product("Lamp")

    def make_product(self, name, **extra):
        values = {
            "category": self.category,
            "name": name,
            "slug": name.lower(),
            "sku": name.upper(),
            "price": Decimal("10.00"),
            "stock_quantity": 5,
        }
        values.update(extra)
        return Product.objects.create(**values)
