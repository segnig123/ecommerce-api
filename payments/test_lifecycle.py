from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase

from carts.models import Cart, CartItem
from orders.models import Order
from orders.services import confirm_paid_session
from orders.tasks import release_abandoned_orders
from payments.models import Payment
from payments.views import StripeWebhookView
from products.models import Category, Product

SESSION = "stripe.checkout.Session."


def session(state="open"):
    return SimpleNamespace(id="cs_1", url="https://stripe.test/cs_1", status=state)


class OrderLifecycleTests(APITestCase):
    def setUp(self):
        users = get_user_model().objects
        self.user = users.create_user(
            username="buyer", email="buyer@example.com", password="pass12345!"
        )
        self.admin = users.create_superuser(
            username="boss", email="boss@example.com", password="pass12345!"
        )
        category = Category.objects.create(name="c", slug="c")
        self.product = Product.objects.create(
            category=category, name="n", slug="n",
            price=Decimal("10"), stock_quantity=5,
        )
        cart = Cart.objects.create(user=self.user)
        self.item = CartItem.objects.create(
            cart=cart, product=self.product, quantity=2
        )
        self.client.force_authenticate(self.user)

    def checkout(self):
        return self.client.post(
            reverse("orders:checkout"),
            {"shipping_address": "Jimma", "shipping_phone": "+251900000000"},
            format="json",
        )

    def pay(self, order_id):
        return self.client.post(
            reverse("payments:payment-create"), {"order": order_id}, format="json"
        )

    def start_payment(self):
        order_id = self.checkout().data["id"]
        with patch(SESSION + "create", return_value=session()):
            self.pay(order_id)
        return Order.objects.get(pk=order_id), Payment.objects.get()

    def stock(self):
        self.product.refresh_from_db()
        return self.product.stock_quantity

    def test_second_payment_request_reuses_the_session(self):
        order, _ = self.start_payment()
        with patch(SESSION + "retrieve", return_value=session()), \
                patch(SESSION + "create") as create:
            response = self.pay(order.id)
        self.assertEqual(response.status_code, 200)
        create.assert_not_called()
        self.assertEqual(Payment.objects.count(), 1)

    def test_new_checkout_replaces_the_unpaid_order(self):
        order, _ = self.start_payment()
        with patch(SESSION + "retrieve", return_value=session()), \
                patch(SESSION + "expire") as expire:
            self.assertEqual(self.checkout().status_code, 201)
        expire.assert_called_once_with("cs_1")
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual(self.stock(), 3)

    def test_checkout_is_blocked_while_payment_is_confirming(self):
        self.start_payment()
        with patch(SESSION + "retrieve", return_value=session("complete")):
            self.assertEqual(self.checkout().status_code, 409)
        self.assertEqual(Order.objects.count(), 1)
        self.assertEqual(self.stock(), 3)

    def test_success_removes_only_purchased_quantity_and_emails_once(self):
        order, payment = self.start_payment()
        self.item.quantity = 3
        self.item.save()
        event = {"id": "cs_1", "payment_status": "paid", "payment_intent": "pi_1",
                 "amount_total": 2000, "currency": "usd",
                 "metadata": {"payment_id": str(payment.id)}}
        with patch("orders.tasks.send_order_confirmation_email.apply_async") as mail, \
                self.captureOnCommitCallbacks(execute=True):
            confirm_paid_session(event)
            confirm_paid_session(event)
        self.item.refresh_from_db()
        self.assertEqual(self.item.quantity, 1)
        mail.assert_called_once()

    def test_expiry_returns_stock_once(self):
        self.start_payment()
        StripeWebhookView.handle_checkout_expired({"id": "cs_1"})
        StripeWebhookView.handle_checkout_expired({"id": "cs_1"})
        self.assertEqual(self.stock(), 5)
        self.assertEqual(CartItem.objects.count(), 1)

    def test_admin_cancel_returns_stock_and_cannot_be_reopened(self):
        order_id = self.checkout().data["id"]
        url = reverse("orders:order-status-update", kwargs={"pk": order_id})
        self.client.force_authenticate(self.admin)
        self.client.patch(url, {"status": "cancelled"}, format="json")
        response = self.client.patch(url, {"status": "pending"}, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.stock(), 5)

    def test_abandoned_order_is_released(self):
        self.checkout()
        self.assertEqual(release_abandoned_orders(), 0)
        Order.objects.update(created_at=timezone.now() - timedelta(hours=2))
        self.assertEqual(release_abandoned_orders(), 1)
        self.assertEqual(self.stock(), 5)

    @override_settings(CLEANUP_SECRET="s3cret")
    def test_cleanup_endpoint_requires_the_secret(self):
        url = reverse("orders:release-abandoned")
        self.client.force_authenticate(user=None)
        self.assertEqual(self.client.post(url).status_code, 403)
        wrong = self.client.post(url, HTTP_X_CLEANUP_SECRET="nope")
        self.assertEqual(wrong.status_code, 403)
        right = self.client.post(url, HTTP_X_CLEANUP_SECRET="s3cret")
        self.assertEqual(right.data, {"released": 0})

    @override_settings(CLEANUP_SECRET="")
    def test_cleanup_endpoint_is_off_without_a_secret(self):
        response = self.client.post(reverse("orders:release-abandoned"))
        self.assertEqual(response.status_code, 403)

    def test_customer_cancels_only_their_own_unpaid_order(self):
        order, _ = self.start_payment()
        url = reverse("orders:order-cancel", kwargs={"pk": order.pk})

        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(url).status_code, 404)

        self.client.force_authenticate(self.user)
        with patch(SESSION + "retrieve", return_value=session()), \
                patch(SESSION + "expire"):
            response = self.client.post(url)

        self.assertEqual(response.data["status"], "cancelled")
        self.assertEqual(response.data["payment_status"], "cancelled")
        self.assertEqual(self.stock(), 5)

    def test_checkout_rejects_an_invalid_phone(self):
        response = self.client.post(
            reverse("orders:checkout"),
            {"shipping_address": "Jimma", "shipping_phone": "x"},
            format="json",
        )
        self.assertEqual(response.status_code, 400)
