from django.urls import path

from .views import (
    CheckoutView,
    OrderListView,
    OrderDetailView,
    OrderStatusUpdateView,
    ReleaseAbandonedOrdersView,
    OrderCancelView,
)

app_name = "orders"

urlpatterns = [
    path("<int:pk>/cancel/", OrderCancelView.as_view(), name="order-cancel"),
    path(
        "release-abandoned/",
        ReleaseAbandonedOrdersView.as_view(),
        name="release-abandoned",
    ),
    path(
        "checkout/",
        CheckoutView.as_view(),
        name="checkout"
    ),
     path(
        "",
        OrderListView.as_view(),
        name="order-list"
    ),

    path(
        "<int:pk>/",
        OrderDetailView.as_view(),
        name="order-detail"
    ),
    path(
    "<int:pk>/status/",
    OrderStatusUpdateView.as_view(),
    name="order-status-update"
),
]