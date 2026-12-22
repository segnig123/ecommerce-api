import logging
import time

import stripe

from decimal import Decimal

from django.conf import settings

from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from rest_framework.permissions import IsAuthenticated

from .models import Payment,StripeEvent
from .serializers import PaymentSerializer

from django.db import transaction
from django.utils import timezone

from rest_framework.permissions import AllowAny

from orders.models import Order
from orders.services import cancel_order, lock_cart, remove_purchased_items
from orders.tasks import send_order_confirmation_email

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema

logger = logging.getLogger(__name__)


def with_order(url, order_id):
    """Tell the frontend which order the customer is returning from."""
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}order={order_id}"


class PaymentCreateView(APIView):
    """Create a payment and generate a Stripe Checkout Session."""

    serializer_class = PaymentSerializer
    permission_classes = [IsAuthenticated]

    def post(self, request):
        """Create a Stripe Checkout Session for an order."""

        serializer = PaymentSerializer(
            data=request.data,
            context={"request": request}
        )

        serializer.is_valid(raise_exception=True)
        order_id = serializer.validated_data["order"].pk
        stripe.api_key = settings.STRIPE_SECRET_KEY

        # The order lock stops two requests from creating two sessions.
        with transaction.atomic():
            order = Order.objects.select_for_update().get(pk=order_id)

            if order.status != Order.Status.PENDING:
                return Response(
                    {"error": "This order can no longer be paid."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            existing = order.payments.filter(
                status__in=[Payment.Status.PENDING, Payment.Status.FAILED],
                stripe_checkout_session_id__isnull=False,
            ).first()

            if existing:
                return self.resume_session(order, existing)

            return self.create_session(serializer.save())

    def resume_session(self, order, payment):
        """Send the customer back to the session they already have."""
        try:
            session = stripe.checkout.Session.retrieve(
                payment.stripe_checkout_session_id
            )
        except stripe.StripeError:
            return Response(
                {"error": "Payment initialization failed."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        if session.status == "open":
            return Response(
                {
                    "message": "Checkout session resumed.",
                    "payment_id": payment.id,
                    "checkout_url": session.url,
                },
                status=status.HTTP_200_OK,
            )

        if session.status == "complete":
            return Response(
                {"error": "Your payment is being confirmed."},
                status=status.HTTP_409_CONFLICT,
            )

        cancel_order(order)
        return Response(
            {"error": "This checkout expired. Please check out again."},
            status=status.HTTP_400_BAD_REQUEST,
        )

    def create_session(self, payment):
        try:
            session = stripe.checkout.Session.create(
                mode="payment",
                allowed_payment_method_types=["card"],
                line_items=[
                    {
                        "price_data": {
                            "currency": payment.currency,
                            "product_data": {
                                "name": f"Order #{payment.order_id}",
                            },
                            "unit_amount": int(payment.amount * Decimal("100")),
                        },
                        "quantity": 1,
                    }
                ],
                # Stripe's minimum lifetime is 30 minutes.
                expires_at=int(time.time()) + 35 * 60,
                success_url=with_order(
                    settings.STRIPE_SUCCESS_URL, payment.order_id
                ),
                cancel_url=with_order(
                    settings.STRIPE_CANCEL_URL, payment.order_id
                ),
                metadata={
                    "payment_id": str(payment.id),
                    "order_id": str(payment.order_id),
                },
                payment_intent_data={
                    "metadata": {
                        "payment_id": str(payment.id),
                        "order_id": str(payment.order_id),
                    }
                },
            )
        except stripe.StripeError:
            logger.exception("Stripe session creation failed")
            payment.status = Payment.Status.FAILED
            payment.failure_message = "Unable to create Stripe checkout session."
            payment.save(update_fields=["status", "failure_message", "updated_at"])

            return Response(
                {"error": "Payment initialization failed."},
                status=status.HTTP_502_BAD_GATEWAY,
            )

        payment.stripe_checkout_session_id = session.id
        payment.save(update_fields=["stripe_checkout_session_id", "updated_at"])

        return Response(
            {
                "message": "Checkout session created successfully.",
                "payment_id": payment.id,
                "checkout_url": session.url,
            },
            status=status.HTTP_201_CREATED,
        )


class StripeWebhookView(APIView):
    """Handle and verify incoming Stripe webhook events."""

    authentication_classes = []
    permission_classes = [AllowAny]

    @extend_schema(
        request=OpenApiTypes.OBJECT,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request):
        """Verify Stripe events and process each event only once."""

        payload = request.body
        signature = request.headers.get("Stripe-Signature")

        try:
            event = stripe.Webhook.construct_event(
                payload=payload,
                sig_header=signature,
                secret=settings.STRIPE_WEBHOOK_SECRET,
            )

        except ValueError:
            return Response(
               {"error": "Invalid webhook payload."},
               status=status.HTTP_400_BAD_REQUEST,
        )

        except stripe.SignatureVerificationError:
            return Response(
                {"error": "Invalid webhook signature."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        event_id = event["id"]
        event_type = event["type"]
        event_data = event["data"]["object"]

        # Stripe objects are not dicts (no .get), so convert once here.
        if hasattr(event_data, "to_dict"):
            event_data = event_data.to_dict()

        with transaction.atomic():

            stripe_event, created = StripeEvent.objects.get_or_create(
                event_id=event_id,
                defaults={"event_type": event_type},
            )

            if not created:
               return Response(
                   {"message": "Event already processed."},
                   status=status.HTTP_200_OK,
                )

            if event_type == "checkout.session.completed":
               self.handle_checkout_completed(event_data)

            elif event_type == "checkout.session.expired":
               self.handle_checkout_expired(event_data)

            elif event_type == "payment_intent.payment_failed":
              self.handle_payment_failed(event_data)

        return Response(
             {"message": "Webhook received successfully."},
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def lock_order_and_payment(payment):
        """Lock in a fixed order: cart, then order, then payment."""
        lock_cart(payment.order.user_id)
        order = Order.objects.select_for_update().get(pk=payment.order_id)
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        return order, payment

    @staticmethod
    @transaction.atomic
    def handle_checkout_completed(session):
        """Confirm the order once Stripe reports that it is paid."""

        payment_id = session.get("metadata", {}).get("payment_id")

        if not payment_id or session.get("payment_status") != "paid":
            return

        found = Payment.objects.select_related("order").filter(
            id=payment_id,
            stripe_checkout_session_id=session.get("id"),
        ).first()

        if not found:
            return

        order, payment = StripeWebhookView.lock_order_and_payment(found)

        if payment.status in (
            Payment.Status.SUCCEEDED,
            Payment.Status.REFUNDED,
        ):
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
                lambda: send_order_confirmation_email.apply_async(
                    args=[order.id], retry=False
                ),
                robust=True,  # a broker outage must not fail the webhook
            )
        elif order.status == Order.Status.CANCELLED:
            logger.error("Order %s was paid after cancellation: refund it.", order.id)

    @staticmethod
    @transaction.atomic
    def handle_checkout_expired(session):
        """Cancel the payment and its order, and return the stock."""

        found = Payment.objects.select_related("order").filter(
            stripe_checkout_session_id=session.get("id"),
        ).first()

        if not found:
            return

        order, payment = StripeWebhookView.lock_order_and_payment(found)

        if payment.status not in (
            Payment.Status.PENDING,
            Payment.Status.FAILED,
        ):
            return

        payment.status = Payment.Status.CANCELLED
        payment.save(update_fields=["status", "updated_at"])

        another_live_payment = order.payments.filter(
            status__in=[Payment.Status.PENDING, Payment.Status.SUCCEEDED],
            stripe_checkout_session_id__isnull=False,
        ).exists()

        if order.status == Order.Status.PENDING and not another_live_payment:
            cancel_order(order)

    @staticmethod
    @transaction.atomic
    def handle_payment_failed(payment_intent):
        """Record a failed payment attempt."""

        payment_id = payment_intent.get("metadata", {}).get("payment_id")

        if not payment_id:
            return

        payment = Payment.objects.select_for_update().filter(
            id=payment_id,
            status=Payment.Status.PENDING,
        ).first()

        if payment:
            payment.status = Payment.Status.FAILED
            payment.failure_message = (
                payment_intent.get("last_payment_error", {}).get(
                    "message",
                    "Payment failed.",
                )
            )
            payment.save(update_fields=[
                "status",
                "failure_message",
                "updated_at",
            ])