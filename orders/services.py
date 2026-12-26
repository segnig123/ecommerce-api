"""Order lifecycle rules shared by checkout, payments, webhooks and admin."""

import logging
from decimal import Decimal

import stripe

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import APIException

from carts.models import Cart, CartItem
from payments.models import Payment
from products.cache import invalidate_product_cache
from products.models import Product

from .models import Order


logger = logging.getLogger(__name__)

UNPAID = [Payment.Status.PENDING, Payment.Status.FAILED]


class PaymentInProgress(APIException):
    status_code = 409
    default_detail = "Your payment is being confirmed. Please wait a moment."


class PaymentProviderError(APIException):
    status_code = 502
    default_detail = "The payment provider is unavailable. Please try again."


class PaymentMismatch(APIException):
    """A paid Stripe session that does not match our records."""

    status_code = 409
    default_detail = "Paid session does not match a payment in this database."


def lock_cart(user_id):
    """Always lock the cart before the order, to avoid deadlocks."""
    return Cart.objects.select_for_update().filter(user_id=user_id).first()


def expire_open_sessions(order):
    """Make sure an unpaid order can no longer be paid on Stripe."""
    stripe.api_key = settings.STRIPE_SECRET_KEY
    payments = order.payments.filter(
        status__in=UNPAID, stripe_checkout_session_id__isnull=False
    )

    for payment in payments:
        session_id = payment.stripe_checkout_session_id
        try:
            session = stripe.checkout.Session.retrieve(session_id)
            if session.status == "complete":
                raise PaymentInProgress()
            if session.status == "open":
                stripe.checkout.Session.expire(session_id)
        except stripe.StripeError:
            raise PaymentProviderError()


def cancel_order(order):
    """Cancel an order and return its stock once. The order must be locked."""
    if order.status == Order.Status.CANCELLED:
        return

    order.payments.filter(status__in=UNPAID).update(
        status=Payment.Status.CANCELLED, updated_at=timezone.now()
    )

    for item in order.items.all():
        if item.product_id:
            Product.objects.filter(id=item.product_id).update(
                stock_quantity=F("stock_quantity") + item.quantity
            )

    order.status = Order.Status.CANCELLED
    order.save(update_fields=["status", "updated_at"])
    invalidate_product_cache()


def remove_purchased_items(order):
    """Remove only what was bought; keep anything added to the cart later."""
    for item in order.items.all():
        cart_item = CartItem.objects.filter(
            cart__user_id=order.user_id, product_id=item.product_id
        ).first()

        if not cart_item:
            continue

        if cart_item.quantity > item.quantity:
            cart_item.quantity -= item.quantity
            cart_item.save(update_fields=["quantity", "updated_at"])
        else:
            cart_item.delete()


def lock_order_and_payment(payment):
    """Lock in a fixed order: cart, then order, then payment."""
    lock_cart(payment.order.user_id)
    order = Order.objects.select_for_update().get(pk=payment.order_id)
    payment = Payment.objects.select_for_update().get(pk=payment.pk)
    return order, payment


@transaction.atomic
def confirm_paid_session(session):
    """
    Record a paid Checkout Session and confirm its order, only once.

    `session` is a plain dict that came from Stripe: a verified webhook
    or an API retrieval. Never pass it data sent by the browser.
    """
    # Imported here because orders.tasks imports this module.
    from .tasks import queue_order_confirmation

    payment_id = (session.get("metadata") or {}).get("payment_id")

    # Unpaid, or a session that this application did not create.
    if not payment_id or session.get("payment_status") != "paid":
        return

    found = Payment.objects.select_related("order").filter(
        id=payment_id,
        stripe_checkout_session_id=session.get("id"),
    ).first()

    if (
        not found
        or session.get("amount_total") != int(found.amount * Decimal("100"))
        or session.get("currency") != found.currency
    ):
        logger.error("Paid session %s does not match.", session.get("id"))
        raise PaymentMismatch()

    order, payment = lock_order_and_payment(found)

    if payment.status in (Payment.Status.SUCCEEDED, Payment.Status.REFUNDED):
        return

    payment.status = Payment.Status.SUCCEEDED
    payment.stripe_payment_intent_id = session.get("payment_intent")
    payment.paid_at = timezone.now()
    payment.failure_message = ""
    payment.save(update_fields=[
        "status",
        "stripe_payment_intent_id",
        "paid_at",
        "failure_message",
        "updated_at",
    ])

    if order.status == Order.Status.PENDING:
        order.status = Order.Status.CONFIRMED
        order.save(update_fields=["status", "updated_at"])
        remove_purchased_items(order)

        transaction.on_commit(
            lambda: queue_order_confirmation(order.id),
            robust=True,  # a broker outage must not undo the payment
        )
    elif order.status == Order.Status.CANCELLED:
        logger.error("Order %s was paid after cancellation: refund it.", order.id)


def sync_paid_sessions(orders):
    """
    Ask Stripe about unpaid sessions, in case a webhook never arrived.

    Call this before opening a transaction, so that a later error
    cannot roll back a confirmed payment.
    """
    stripe.api_key = settings.STRIPE_SECRET_KEY
    session_ids = Payment.objects.filter(
        order__in=orders.filter(status=Order.Status.PENDING),
        status__in=UNPAID,
        stripe_checkout_session_id__isnull=False,
    ).values_list("stripe_checkout_session_id", flat=True)

    for session_id in list(session_ids):
        try:
            session = stripe.checkout.Session.retrieve(session_id)
            if session.status == "complete" and hasattr(session, "to_dict"):
                confirm_paid_session(session.to_dict())
        except (stripe.StripeError, PaymentMismatch):
            # The order stays pending; the caller's own checks still apply.
            logger.warning("Could not sync session %s.", session_id, exc_info=True)
