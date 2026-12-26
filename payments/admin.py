from django.contrib import admin, messages
from rest_framework.exceptions import APIException

from .models import Payment, Refund, StripeEvent
from .refunds import refund_payment


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    actions = ["refund_in_full"]

    @admin.action(
        description="Refund in full through Stripe", permissions=["change"]
    )
    def refund_in_full(self, request, queryset):
        for payment in queryset:
            try:
                refund = refund_payment(payment.pk, request.user)
            except APIException as error:
                self.message_user(
                    request,
                    f"Payment #{payment.pk}: {error.detail}",
                    messages.ERROR,
                )
            else:
                self.message_user(
                    request, f"Payment #{payment.pk}: refund {refund.status}."
                )

    list_display = (
        "id",
        "order",
        "amount",
        "currency",
        "status",
        "stripe_checkout_session_id",
        "paid_at",
        "created_at",
    )

    list_filter = ("status", "currency", "created_at")
    search_fields = (
        "stripe_checkout_session_id",
        "stripe_payment_intent_id",
        "order__id",
    )

    readonly_fields = (
        "created_at",
        "updated_at",
        "paid_at",
    )


@admin.register(StripeEvent)
class StripeEventAdmin(admin.ModelAdmin):
    list_display = ("event_id", "event_type", "created_at")
    list_filter = ("event_type", "created_at")
    search_fields = ("event_id", "event_type")


@admin.register(Refund)
class RefundAdmin(admin.ModelAdmin):
    """Read-only audit trail."""

    list_display = (
        "id",
        "payment",
        "amount",
        "status",
        "requested_by",
        "created_at",
    )
    list_filter = ("status", "created_at")
    search_fields = ("stripe_refund_id",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
