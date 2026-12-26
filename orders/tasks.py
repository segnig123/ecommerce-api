import logging
import smtplib
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from config.emails import run_in_background
from payments.models import Payment

from .models import Order
from .services import (
    cancel_order,
    expire_open_sessions,
    lock_cart,
    sync_paid_sessions,
)

logger = logging.getLogger(__name__)


@shared_task(
    autoretry_for=(smtplib.SMTPException, OSError, TimeoutError),
    retry_backoff=30,
    retry_backoff_max=600,
    retry_jitter=True,
    max_retries=5,
)
def send_order_confirmation_email(order_id):
    order = (
        Order.objects
        .select_related("user")
        .prefetch_related("items")
        .get(id=order_id)
    )

    subject = f"Order Confirmation - {order.order_number}"

    items = "\n".join([
        f"{item.product_name} x {item.quantity} - ${item.subtotal}"
        for item in order.items.all()
    ])

    message = f"""
Hello {order.user.username},

Thank you for your purchase!

Your order has been successfully placed.

Order Number: {order.order_number}
Order Status: {order.status}

Items:
{items}

Total Amount: ${order.total_amount}

Shipping Address:
{order.shipping_address}

Thank you for shopping with us!
"""

    send_mail(
        subject=subject,
        message=message,
        from_email=None,
        recipient_list=[order.user.email],
        fail_silently=False,
    )

    return f"Confirmation email sent for order {order.order_number}"


def queue_order_confirmation(order_id):
    """Hand the confirmation e-mail to a worker, or send it from this process."""
    if settings.ORDER_EMAIL_DELIVERY == "direct":
        run_in_background(send_order_confirmation_email, order_id)
    else:
        send_order_confirmation_email.apply_async(args=[order_id], retry=False)


@shared_task
def release_abandoned_orders():
    """Return the stock held by orders that were never paid."""
    cutoff = timezone.now() - timedelta(hours=1)
    stale = (
        Order.objects
        .filter(status=Order.Status.PENDING, created_at__lt=cutoff)
        .exclude(payments__status=Payment.Status.SUCCEEDED)
        .exclude(payments__created_at__gte=cutoff)
        .values_list("id", "user_id")
    )
    released = 0

    for order_id, user_id in list(stale):
        sync_paid_sessions(Order.objects.filter(id=order_id))
        try:
            with transaction.atomic():
                lock_cart(user_id)
                order = Order.objects.select_for_update().filter(
                    id=order_id, status=Order.Status.PENDING
                ).first()

                if order:
                    expire_open_sessions(order)
                    cancel_order(order)
                    released += 1
        except APIException:
            logger.warning("Could not release order %s yet.", order_id)

    return released
