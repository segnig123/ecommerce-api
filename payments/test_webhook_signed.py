import hashlib
import hmac
import json
import time
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APITestCase

from orders.models import Order
from .models import Payment


@override_settings(STRIPE_WEBHOOK_SECRET="whsec_test")
class SignedWebhookTests(APITestCase):
    """Use real Stripe objects instead of mocked dictionaries."""

    def test_decline_then_success_confirms_order(self):
        user = get_user_model().objects.create_user(
            username="buyer", email="buyer@example.com", password="pass12345!"
        )
        order = Order.objects.create(
            user=user, shipping_address="Jimma", shipping_phone="1",
            total_amount=Decimal("10.00"),
        )
        payment = Payment.objects.create(
            order=order, amount=order.total_amount,
            stripe_checkout_session_id="cs_1",
        )
        metadata = {"payment_id": str(payment.id)}
        self.send("evt_1", "payment_intent.payment_failed",
                  {"object": "payment_intent", "id": "pi_1", "metadata": metadata,
                   "last_payment_error": {"message": "Card declined."}})
        self.send("evt_2", "checkout.session.completed",
                  {"object": "checkout.session", "id": "cs_1", "payment_status": "paid",
                   "payment_intent": "pi_1", "metadata": metadata,
                   "amount_total": 1000, "currency": "usd"})
        order.refresh_from_db()
        payment.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CONFIRMED)
        self.assertEqual(payment.status, Payment.Status.SUCCEEDED)

    def send(self, event_id, event_type, data):
        body = json.dumps({"id": event_id, "object": "event",
                           "type": event_type, "data": {"object": data}})
        stamp = int(time.time())
        digest = hmac.new(b"whsec_test", f"{stamp}.{body}".encode(),
                          hashlib.sha256).hexdigest()
        response = self.client.post(
            reverse("payments:stripe-webhook"), data=body,
            content_type="application/json",
            HTTP_STRIPE_SIGNATURE=f"t={stamp},v1={digest}",
        )
        self.assertEqual(response.status_code, 200)
