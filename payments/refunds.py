"""Full refunds, shared by the staff API, Django admin and Stripe webhooks."""

import logging

import stripe

from django.conf import settings
from django.db import transaction
from rest_framework.exceptions import APIException, ValidationError

from orders.models import Order
from orders.services import (
    PaymentProviderError,
    cancel_order,
    lock_order_and_payment,
)

from .models import Payment, Refund

logger = logging.getLogger(__name__)

# Orders that have not left the warehouse: cancel them and restock.
RESTOCKABLE = (
    Order.Status.PENDING,
    Order.Status.CONFIRMED,
    Order.Status.PROCESSING,
)


class RefundRejected(APIException):
    status_code = 502
    default_detail = "Stripe rejected the refund."


@transaction.atomic
def start_refund(payment_id, user, reason=""):
    """Reserve the one refund record for this payment."""
    found = Payment.objects.select_related("order").get(pk=payment_id)
    _, payment = lock_order_and_payment(found)

    if payment.status == Payment.Status.REFUNDED:
        raise ValidationError({"detail": "This payment is already refunded."})
    if (
        payment.status != Payment.Status.SUCCEEDED
        or not payment.stripe_payment_intent_id
    ):
        raise ValidationError({"detail": "Only paid payments can be refunded."})

    existing = payment.refunds.exclude(status=Refund.Status.FAILED).first()
    if existing:
        # No Stripe id means an earlier call never got an answer: safe to retry.
        if existing.stripe_refund_id:
            raise ValidationError({"detail": "A refund is already in progress."})
        return existing

    return Refund.objects.create(
        payment=payment,
        amount=payment.amount,
        currency=payment.currency,
        requested_by=user,
        reason=reason,
    )


@transaction.atomic
def apply_refund_status(refund_id, stripe_status, stripe_refund_id):
    """Bring our records in line with Stripe. Safe to call repeatedly."""
    found = Refund.objects.select_related("payment__order").get(pk=refund_id)
    order, payment = lock_order_and_payment(found.payment)
    refund = Refund.objects.select_for_update().get(pk=refund_id)
    refund.stripe_refund_id = stripe_refund_id or refund.stripe_refund_id

    if stripe_status == "succeeded" and refund.status == Refund.Status.PENDING:
        refund.status = Refund.Status.SUCCEEDED
        payment.status = Payment.Status.REFUNDED
        payment.save(update_fields=["status", "updated_at"])
        if order.status in RESTOCKABLE:
            cancel_order(order)

    elif stripe_status in ("failed", "canceled"):
        if refund.status == Refund.Status.SUCCEEDED:
            # Rare: a bank returned the money after success.
            payment.status = Payment.Status.SUCCEEDED
            payment.save(update_fields=["status", "updated_at"])
            logger.error("Refund %s failed after succeeding.", refund.pk)
        refund.status = Refund.Status.FAILED
        refund.failure_message = "Stripe could not complete the refund."

    refund.save()
    return refund


def refund_payment(payment_id, user, reason=""):
    refund = start_refund(payment_id, user, reason)
    stripe.api_key = settings.STRIPE_SECRET_KEY

    # Outside any transaction: the record survives whatever Stripe does.
    try:
        result = stripe.Refund.create(
            payment_intent=refund.payment.stripe_payment_intent_id,
            metadata={"refund_id": str(refund.pk)},
            idempotency_key=f"addismart-refund-{refund.pk}-{refund.payment.stripe_payment_intent_id}",
        )
    except (stripe.InvalidRequestError, stripe.CardError) as error:
        logger.warning("Refund %s rejected by Stripe.", refund.pk, exc_info=True)
        refund.status = Refund.Status.FAILED
        refund.failure_message = error.user_message or "Rejected by Stripe."
        refund.save(update_fields=["status", "failure_message", "updated_at"])
        raise RefundRejected()
    except stripe.StripeError:
        # Outcome unknown: stay pending so a retry reuses the idempotency key.
        logger.exception("Refund %s got no answer from Stripe.", refund.pk)
        raise PaymentProviderError()

    return apply_refund_status(refund.pk, result.status, result.id)


def sync_refund_event(data):
    """Handle a `refund.*` webhook object (a plain dict)."""
    payment = Payment.objects.filter(
        stripe_payment_intent_id=data.get("payment_intent")
    ).first() if data.get("payment_intent") else None

    if not payment:
        return

    refund = Refund.objects.filter(stripe_refund_id=data.get("id")).first()

    if not refund:
        refund = payment.refunds.filter(
            status=Refund.Status.PENDING, stripe_refund_id__isnull=True
        ).first()

    if not refund:
        # Made in the Stripe dashboard. Only full refunds are supported.
        if data.get("amount") != int(payment.amount * 100):
            logger.error("Partial refund on payment %s ignored.", payment.pk)
            return
        if data.get("status") in ("failed", "canceled"):
            return
        if payment.refunds.exclude(status=Refund.Status.FAILED).exists():
            return
        refund = Refund.objects.create(
            payment=payment,
            amount=payment.amount,
            currency=payment.currency,
        )

    apply_refund_status(refund.pk, data.get("status"), data.get("id"))
