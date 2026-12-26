from decimal import Decimal
from unittest.mock import patch

import stripe
from django.contrib.auth import get_user_model
from django.test import override_settings

from config.test_utils import PASSWORD, ShopTestCase
from orders.models import Order, OrderItem
from payments.models import Payment, Refund
from payments.refunds import sync_refund_event


def stripe_refund(status="succeeded", refund_id="re_1"):
    return type("R", (), {"status": status, "id": refund_id})()


@patch("stripe.Refund.create")
class RefundTests(ShopTestCase):
    def setUp(self):
        super().setUp()
        self.order = Order.objects.create(
            user=self.customer,
            status=Order.Status.CONFIRMED,
            shipping_address="Jimma",
            shipping_phone="+251900000000",
            total_amount=Decimal("20.00"),
        )
        OrderItem.objects.create(
            order=self.order,
            product=self.product,
            product_name="Lamp",
            unit_price=Decimal("10.00"),
            quantity=2,
        )
        self.payment = Payment.objects.create(
            order=self.order,
            amount=Decimal("20.00"),
            status=Payment.Status.SUCCEEDED,
            stripe_payment_intent_id="pi_1",
        )
        self.url = f"/api/payments/{self.payment.pk}/refund/"
        self.client.force_authenticate(self.staff)

    def assert_state(self, payment, order, stock):
        self.payment.refresh_from_db()
        self.order.refresh_from_db()
        self.product.refresh_from_db()
        self.assertEqual(
            (self.payment.status, self.order.status, self.product.stock_quantity),
            (payment, order, stock),
        )

    def event(self, **extra):
        data = {
            "id": "re_1",
            "payment_intent": "pi_1",
            "amount": 2000,
            "status": "succeeded",
        }
        data.update(extra)
        sync_refund_event(data)

    def test_full_refund_updates_everything_once(self, create):
        create.return_value = stripe_refund()
        self.assertEqual(self.client.post(self.url).status_code, 201)
        self.assert_state("refunded", "cancelled", 7)
        self.assertEqual(Refund.objects.get().requested_by, self.staff)

        self.assertEqual(self.client.post(self.url).status_code, 400)
        self.event()
        self.assert_state("refunded", "cancelled", 7)
        create.assert_called_once()

        self.client.force_authenticate(self.customer)
        order = self.client.get(f"/api/orders/{self.order.pk}/").json()
        self.assertEqual(order["payment_status"], "refunded")

    def test_shipped_orders_are_not_restocked(self, create):
        create.return_value = stripe_refund()
        Order.objects.filter(pk=self.order.pk).update(status="shipped")
        self.client.post(self.url)
        self.assert_state("refunded", "shipped", 5)

    def test_only_staff_may_refund(self, create):
        for user, code in ((None, 401), (self.customer, 403)):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.post(self.url).status_code, code)
        create.assert_not_called()

    def test_unpaid_payment_cannot_be_refunded(self, create):
        Payment.objects.filter(pk=self.payment.pk).update(status="pending")
        self.assertEqual(self.client.post(self.url).status_code, 400)
        create.assert_not_called()

    def test_rejection_is_recorded_and_can_be_retried(self, create):
        create.side_effect = stripe.InvalidRequestError("no", None)
        self.assertEqual(self.client.post(self.url).status_code, 502)
        self.assert_state("succeeded", "confirmed", 5)
        self.assertEqual(Refund.objects.get().status, "failed")

        create.side_effect = None
        create.return_value = stripe_refund()
        self.assertEqual(self.client.post(self.url).status_code, 201)

    def test_lost_connection_retries_with_the_same_key(self, create):
        create.side_effect = stripe.APIConnectionError("down")
        self.assertEqual(self.client.post(self.url).status_code, 502)
        create.side_effect = None
        create.return_value = stripe_refund()
        self.client.post(self.url)
        first, second = create.call_args_list
        self.assertEqual(
            first.kwargs["idempotency_key"], second.kwargs["idempotency_key"]
        )
        self.assertEqual(Refund.objects.count(), 1)

    def test_pending_refund_is_completed_by_webhook(self, create):
        create.return_value = stripe_refund("pending")
        self.client.post(self.url)
        self.assert_state("succeeded", "confirmed", 5)
        self.assertEqual(self.client.post(self.url).status_code, 400)
        self.event()
        self.assert_state("refunded", "cancelled", 7)

    def test_dashboard_refunds_are_recorded(self, create):
        self.event()
        self.assert_state("refunded", "cancelled", 7)
        self.assertIsNone(Refund.objects.get().requested_by)

    def test_partial_dashboard_refunds_are_ignored(self, create):
        with self.assertLogs("payments.refunds", "ERROR"):
            self.event(amount=500)
        self.assert_state("succeeded", "confirmed", 5)

    def test_signed_webhook_route_handles_refunds(self, create):
        event = {
            "id": "evt_r",
            "type": "refund.updated",
            "data": {
                "object": {
                    "id": "re_9",
                    "payment_intent": "pi_1",
                    "amount": 2000,
                    "status": "succeeded",
                }
            },
        }
        with patch("stripe.Webhook.construct_event", return_value=event):
            response = self.client.post(
                "/api/payments/webhook/", {}, format="json"
            )
        self.assertEqual(response.status_code, 200)
        self.assert_state("refunded", "cancelled", 7)

    # Admin pages need collectstatic under manifest storage; CI does not run it.
    @override_settings(
        STORAGES={
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
            }
        }
    )
    def test_admin_action_refunds_once(self, create):
        create.return_value = stripe_refund()
        admin = get_user_model().objects.create_superuser(
            "root", "root@example.com", PASSWORD
        )
        self.client.force_login(admin)
        data = {"action": "refund_in_full", "_selected_action": [self.payment.pk]}
        for _ in range(2):
            response = self.client.post(
                "/admin/payments/payment/", data, format="multipart", follow=True
            )
            self.assertEqual(response.status_code, 200)
        self.assert_state("refunded", "cancelled", 7)
        create.assert_called_once()
