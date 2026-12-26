import re

from django.db import transaction
from rest_framework import serializers
from .models import Order, OrderItem
from .services import cancel_order, expire_open_sessions, lock_cart


class OrderItemSerializer(serializers.ModelSerializer):
    """Serialize order items using their historical product information."""

    subtotal = serializers.ReadOnlyField()

    class Meta:
        model = OrderItem
        fields = [
            "id",
            "product",
            "product_name",
            "unit_price",
            "quantity",
            "subtotal",
            "created_at",
        ]
        read_only_fields = fields


class OrderSerializer(serializers.ModelSerializer):
    """Serialize an order with its associated items."""

    items = OrderItemSerializer(many=True, read_only=True)
    payment_status = serializers.SerializerMethodField()

    def get_payment_status(self, order) -> str:
        statuses = [payment.status for payment in order.payments.all()]

        for final in ("succeeded", "refunded"):
            if final in statuses:
                return final

        return statuses[0] if statuses else "unpaid"

    class Meta:
        model = Order
        fields = [
            "id",
            "order_number",
            "user",
            "status",
            "payment_status",
            "shipping_address",
            "shipping_phone",
            "total_amount",
            "items",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class CheckoutSerializer(serializers.Serializer):
    """Validate customer shipping information during checkout."""

    shipping_address = serializers.CharField()
    shipping_phone = serializers.CharField(max_length=20)

    def validate_shipping_phone(self, value):
        digits = sum(character.isdigit() for character in value)

        if not re.fullmatch(r"\+?[\d\s-]+", value) or digits < 7:
            raise serializers.ValidationError("Enter a valid phone number.")

        return value


class OrderStatusUpdateSerializer(serializers.ModelSerializer):
    """Allow administrators to update an order's status."""

    status = serializers.ChoiceField(
        choices=Order.Status.choices,
        required=True,
    )

    class Meta:
        model = Order
        fields = ["status"]

    def validate(self, attrs):
        if "status" not in attrs:
            raise serializers.ValidationError({
                "status": "This field is required."
            })

        return attrs

    @transaction.atomic
    def update(self, instance, validated_data):
        lock_cart(instance.user_id)
        order = Order.objects.select_for_update().get(pk=instance.pk)
        new_status = validated_data["status"]
        error = status_change_error(order.status, new_status)

        if error:
            raise serializers.ValidationError({"status": error})

        if new_status == Order.Status.CANCELLED:
            expire_open_sessions(order)
            cancel_order(order)
        else:
            order.status = new_status
            order.save(update_fields=["status", "updated_at"])

        return order


def status_change_error(old, new):
    """Reject changes that would leave stock wrong."""
    if old == Order.Status.CANCELLED and new != old:
        return "A cancelled order cannot be reopened."

    if new == Order.Status.CANCELLED and old in (
        Order.Status.SHIPPED,
        Order.Status.DELIVERED,
    ):
        return "A shipped order cannot be cancelled."

    return None
