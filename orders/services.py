"""Order lifecycle rules shared by checkout, payments, webhooks and admin."""

import stripe

from django.conf import settings
from django.db.models import F
from django.utils import timezone
from rest_framework.exceptions import APIException

from carts.models import Cart, CartItem
from payments.models import Payment
from products.models import Product

from .models import Order


UNPAID = [Payment.Status.PENDING, Payment.Status.FAILED]


class PaymentInProgress(APIException):
    status_code = 409
    default_detail = "Your payment is being confirmed. Please wait a moment."


class PaymentProviderError(APIException):
    status_code = 502
    default_detail = "The payment provider is unavailable. Please try again."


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
