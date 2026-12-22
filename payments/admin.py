from django.contrib import admin
from .models import Payment, StripeEvent


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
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