from decimal import Decimal
from unittest.mock import patch

from django.core import mail
from django.test import override_settings

from config.emails import run_safely
from config.test_utils import ShopTestCase
from orders.models import Order
from orders.tasks import queue_order_confirmation, send_order_confirmation_email


class OrderEmailDeliveryTests(ShopTestCase):
    def setUp(self):
        super().setUp()
        self.order = Order.objects.create(
            user=self.customer,
            shipping_address="Jimma",
            shipping_phone="+251900000000",
            total_amount=Decimal("10.00"),
        )

    @override_settings(ORDER_EMAIL_DELIVERY="celery")
    def test_celery_mode_queues_the_task(self):
        with patch.object(send_order_confirmation_email, "apply_async") as queue:
            queue_order_confirmation(self.order.pk)
        queue.assert_called_once_with(args=[self.order.pk], retry=False)

    @override_settings(ORDER_EMAIL_DELIVERY="direct")
    def test_direct_mode_sends_without_a_worker(self):
        with patch("orders.tasks.run_in_background", run_safely):
            queue_order_confirmation(self.order.pk)
        self.assertIn(str(self.order.order_number), mail.outbox[0].subject)
