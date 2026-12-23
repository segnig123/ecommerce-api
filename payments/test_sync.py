"""Payments stay in sync with Stripe, with or without the webhook."""

import hashlib
import hmac
import json
import time
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

import stripe
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import AccessToken

from carts.models import Cart, CartItem
from orders.models import Order
from orders.tasks import release_abandoned_orders
from payments.models import Payment, StripeEvent
from products.models import Category, Product

SESSION = "stripe.checkout.Session."
SHIPPING = {"shipping_address": "Jimma", "shipping_phone": "+251900000000"}


@override_settings(STRIPE_WEBHOOK_SECRET="whsec_test")
class PaymentSyncTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.user = get_user_model().objects.create_user(
            username="buyer", email="buyer@example.com", password="pass12345!"
        )
        category = Category.objects.create(name="c", slug="c")
        self.product = Product.objects.create(
            category=category, name="n", slug="n",
            price=Decimal("10"), stock_quantity=5,
        )
        self.cart = Cart.objects.create(user=self.user)
        CartItem.objects.create(cart=self.cart, product=self.product, quantity=2)
        self.client.force_authenticate(self.user)

        self.order = Order.objects.get(pk=self.checkout().data["id"])
        self.payment = Payment.objects.create(
            order=self.order, amount=self.order.total_amount,
            stripe_checkout_session_id="cs_1",
        )
        mail = patch("orders.tasks.send_order_confirmation_email.apply_async")
        self.mail = mail.start()
        self.addCleanup(mail.stop)

    def checkout(self):
        return self.client.post(reverse("orders:checkout"), SHIPPING, format="json")

    def data(self, **changes):
        return {
            "object": "checkout.session", "id": "cs_1", "status": "complete",
            "payment_status": "paid", "payment_intent": "pi_1",
            "amount_total": 2000, "currency": "usd",
            "metadata": {"payment_id": str(self.payment.id)}, **changes,
        }

    def stripe_has(self, **changes):
        """Answer retrieve() with a real Stripe object, not a mock."""
        session = stripe.checkout.Session.construct_from(
            self.data(**changes), "sk_test_fake"
        )
        return patch(SESSION + "retrieve", return_value=session)

    def webhook(self, data, event_id="evt_1"):
        body = json.dumps({
            "id": event_id, "object": "event",
            "type": "checkout.session.completed", "data": {"object": data},
        })
        stamp = int(time.time())
        digest = hmac.new(
            b"whsec_test", f"{stamp}.{body}".encode(), hashlib.sha256
        ).hexdigest()
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post(
                reverse("payments:stripe-webhook"), data=body,
                content_type="application/json",
                HTTP_STRIPE_SIGNATURE=f"t={stamp},v1={digest}",
            )

    def assert_state(self, order, payment):
        self.order.refresh_from_db()
        self.payment.refresh_from_db()
        self.assertEqual(self.order.status, order)
        self.assertEqual(self.payment.status, payment)

    def assert_paid(self):
        self.assert_state(Order.Status.CONFIRMED, Payment.Status.SUCCEEDED)

    def test_duplicate_events_are_processed_once(self):
        for event_id in ("evt_1", "evt_1", "evt_2"):
            self.assertEqual(self.webhook(self.data(), event_id).status_code, 200)
        self.assert_paid()
        self.mail.assert_called_once()

    def test_next_checkout_works_after_a_missed_webhook(self):
        CartItem.objects.filter(cart=self.cart).update(quantity=3)
        with self.stripe_has(), self.captureOnCommitCallbacks(execute=True):
            response = self.checkout()
        self.assertEqual(response.status_code, 201)
        self.assert_paid()
        self.assertEqual(response.data["total_amount"], "10.00")
        self.mail.assert_called_once()

    def test_late_webhook_after_sync_changes_nothing(self):
        with self.stripe_has(), self.captureOnCommitCallbacks(execute=True):
            self.checkout()
        self.assertEqual(self.webhook(self.data()).status_code, 200)
        self.mail.assert_called_once()

    def test_cancel_cannot_undo_a_paid_order(self):
        url = reverse("orders:order-cancel", kwargs={"pk": self.order.pk})
        with self.stripe_has():
            self.assertEqual(self.client.post(url).status_code, 400)
        self.assert_paid()

    def test_paying_again_does_not_create_a_second_session(self):
        with self.stripe_has(), patch(SESSION + "create") as create:
            response = self.client.post(
                reverse("payments:payment-create"),
                {"order": self.order.pk}, format="json",
            )
        self.assertEqual(response.status_code, 400)
        create.assert_not_called()
        self.assert_paid()

    def test_cleanup_confirms_instead_of_stalling(self):
        old = timezone.now() - timedelta(hours=2)
        Order.objects.update(created_at=old)
        Payment.objects.update(created_at=old)
        with self.stripe_has():
            self.assertEqual(release_abandoned_orders(), 0)
        self.assert_paid()

    def test_unpaid_complete_session_still_blocks(self):
        with self.stripe_has(payment_status="unpaid"):
            self.assertEqual(self.checkout().status_code, 409)
        self.assert_state(Order.Status.PENDING, Payment.Status.PENDING)

    def test_wrong_amount_is_rejected(self):
        response = self.webhook(self.data(amount_total=1))
        self.assertEqual(response.status_code, 409)
        self.assert_state(Order.Status.PENDING, Payment.Status.PENDING)

    def test_unknown_payment_is_not_recorded_as_processed(self):
        response = self.webhook(self.data(id="cs_other"))
        self.assertEqual(response.status_code, 409)
        self.assertFalse(StripeEvent.objects.exists())

    def test_webhook_is_not_rate_limited(self):
        self.client.force_authenticate(user=None)
        codes = {self.webhook(self.data(), f"evt_{i}").status_code for i in range(40)}
        self.assertEqual(codes, {200})

    @override_settings(STORAGES={"staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}})
    def test_payment_is_listed_in_admin(self):
        boss = get_user_model().objects.create_superuser(
            username="boss", email="boss@example.com", password="pass12345!"
        )
        self.client.force_login(boss)
        response = self.client.get(reverse("admin:payments_payment_changelist"))
        self.assertContains(response, "cs_1")

    def test_expired_token_is_refreshed_and_old_refresh_is_dead(self):
        self.client.force_authenticate(user=None)
        login = self.client.post(
            reverse("token_obtain_pair"),
            {"username": "buyer", "password": "pass12345!"}, format="json",
        ).data

        expired = AccessToken.for_user(self.user)
        expired.set_exp(lifetime=-timedelta(seconds=1))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {expired}")
        self.assertEqual(self.checkout().status_code, 401)

        self.client.credentials()
        body = {"refresh": login["refresh"]}
        new = self.client.post(reverse("token_refresh"), body, format="json")
        again = self.client.post(reverse("token_refresh"), body, format="json")
        self.assertEqual((new.status_code, again.status_code), (200, 401))

        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {new.data['access']}")
        CartItem.objects.filter(cart=self.cart).update(quantity=3)
        with self.stripe_has():
            self.assertEqual(self.checkout().status_code, 201)
