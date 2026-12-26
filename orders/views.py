import hmac

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated, IsAdminUser
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.generics import UpdateAPIView,ListAPIView, RetrieveAPIView

from carts.models import CartItem
from products.cache import invalidate_product_cache
from products.models import Product

from .models import Order, OrderItem
from .serializers import CheckoutSerializer, OrderSerializer, OrderStatusUpdateSerializer

from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import SearchFilter, OrderingFilter

from drf_spectacular.utils import extend_schema, extend_schema_view

from .docs import (
    checkout_docs,
    order_list_docs,
    order_detail_docs,
    order_status_update_docs,
)
from .services import (
    cancel_order,
    expire_open_sessions,
    lock_cart,
    sync_paid_sessions,
)
from .tasks import release_abandoned_orders

@checkout_docs
class CheckoutView(APIView):
    """Create an order from the authenticated user's shopping cart."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        serializer = CheckoutSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Confirm anything already paid before replacing unpaid orders.
        sync_paid_sessions(Order.objects.filter(user=request.user))

        with transaction.atomic():

            # Lock the cart so two checkouts cannot run at the same time.
            lock_cart(request.user.id)

            cart_items = list(
                CartItem.objects
                .filter(cart__user=request.user)
                .select_related("product")
                .order_by("product_id")
            )

            if not cart_items:
                return Response(
                    {"detail": "Your shopping cart is empty."},
                    status=status.HTTP_400_BAD_REQUEST
                )

            # A new checkout replaces any unpaid order and frees its stock.
            unpaid_orders = Order.objects.select_for_update().filter(
                user=request.user, status=Order.Status.PENDING
            )
            for old_order in unpaid_orders:
                expire_open_sessions(old_order)
                cancel_order(old_order)

            # Lock products to prevent concurrent stock deductions.
            product_ids = [item.product_id for item in cart_items]

            products = {
                product.id: product
                for product in Product.objects
                .select_related("category")
                .select_for_update(of=("self",))
                .filter(id__in=product_ids)
            }

            total_amount = 0
            order_items = []

            # Validate products and calculate the total.
            for cart_item in cart_items:
                product = products.get(cart_item.product_id)

                if (
                    product is None
                    or not product.is_active
                    or not product.category.is_active
                ):
                    return Response(
                        {
                            "detail": (
                                f"{cart_item.product.name} is unavailable."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST
                    )

                if product.stock_quantity < cart_item.quantity:
                    return Response(
                        {
                            "detail": (
                                f"Insufficient stock for {product.name}. "
                                f"Available: {product.stock_quantity}."
                            )
                        },
                        status=status.HTTP_400_BAD_REQUEST
                    )

                subtotal = product.price * cart_item.quantity
                total_amount += subtotal

                order_items.append(
                    OrderItem(
                        product=product,
                        product_name=product.name,
                        unit_price=product.price,
                        quantity=cart_item.quantity
                    )
                )

            # Create the order.
            order = Order.objects.create(
                user=request.user,
                shipping_address=serializer.validated_data[
                    "shipping_address"
                ],
                shipping_phone=serializer.validated_data[
                    "shipping_phone"
                ],
                total_amount=total_amount
            )

            # Associate order items with the new order.
            for item in order_items:
                item.order = order

            OrderItem.objects.bulk_create(order_items)

            # Deduct product stock.
            for item in order_items:
                Product.objects.filter(id=item.product_id).update(
                    stock_quantity=F("stock_quantity") - item.quantity
                )

            invalidate_product_cache()

        return Response(
            OrderSerializer(order).data,
            status=status.HTTP_201_CREATED
        )


@order_list_docs
class OrderListView(ListAPIView):
    """Return the authenticated user's order history."""

    serializer_class = OrderSerializer
    permission_classes = [IsAuthenticated]

    filter_backends = [
        DjangoFilterBackend,
        SearchFilter,
        OrderingFilter,
    ]

    filterset_fields = ["status"]

    search_fields = ["order_number"]

    ordering_fields = [
        "created_at",
        "updated_at",
        "total_amount",
        "status",
    ]

    ordering = ["-created_at"]

    def get_queryset(self):
        if getattr(self, "swagger_fake_view", False):
            return Order.objects.none()

        return (
            Order.objects
            .filter(user=self.request.user)
            .prefetch_related("items", "payments")
        )

@order_detail_docs
class OrderDetailView(RetrieveAPIView):
    """Retrieve details of an order belonging to the authenticated user."""

    serializer_class = OrderSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        return (
            Order.objects
            .filter(user=self.request.user)
            .prefetch_related("items", "payments")
        )

@order_status_update_docs
class OrderStatusUpdateView(UpdateAPIView):
    """Allow administrators to update an order's status."""

    queryset = Order.objects.all()
    serializer_class = OrderStatusUpdateSerializer
    permission_classes = [IsAdminUser]


@extend_schema(exclude=True)
class ReleaseAbandonedOrdersView(APIView):
    """Run the stock cleanup for a scheduler that knows the shared secret."""

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        secret = settings.CLEANUP_SECRET
        provided = request.headers.get("X-Cleanup-Secret", "")

        if not secret or not hmac.compare_digest(
            provided.encode(), secret.encode()
        ):
            return Response(status=status.HTTP_403_FORBIDDEN)

        return Response({"released": release_abandoned_orders()})


class OrderCancelView(APIView):
    """Let customers cancel their own unpaid order and free its stock."""

    permission_classes = [IsAuthenticated]

    @extend_schema(request=None, responses=OrderSerializer)
    def post(self, request, pk):
        sync_paid_sessions(Order.objects.filter(pk=pk, user=request.user))

        with transaction.atomic():
            lock_cart(request.user.id)
            order = get_object_or_404(
                Order.objects.select_for_update(), pk=pk, user=request.user
            )

            if order.status != Order.Status.PENDING:
                return Response(
                    {"detail": "Only unpaid orders can be cancelled."},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            expire_open_sessions(order)
            cancel_order(order)

        return Response(OrderSerializer(order).data)
