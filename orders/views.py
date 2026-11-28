from datetime import datetime, timedelta

from django.db.models import Prefetch
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from accounts.permissions import IsStaffOrManager
from tables.booking import restaurant_tz

from . import workflow
from .models import Order, OrderItem, OrderStatusChange
from .serializers import (
    NotEnoughStockSerializer,
    OrderCreateSerializer,
    OrderListQuerySerializer,
    OrderSerializer,
    OrderStatusInSerializer,
)
from .services import NotEnoughStock, place_order

STAFF_ERRORS = {
    401: OpenApiResponse(description="Not logged in."),
    403: OpenApiResponse(description="Not staff or a manager (customers can't see orders)."),
}
NOT_FOUND = OpenApiResponse(description="Order not found.")


class OrderViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet):
    """Orders taken by staff. Customers get 403 on every endpoint."""

    serializer_class = OrderSerializer
    permission_classes = [IsStaffOrManager]
    lookup_value_regex = r"\d+"

    def get_queryset(self):
        return (
            Order.objects.select_related("table", "created_by")
            .prefetch_related(
                Prefetch("items", OrderItem.objects.select_related("menu_item")),
                Prefetch("status_changes", OrderStatusChange.objects.select_related("changed_by")),
            )
            .order_by("-created_at", "-pk")
        )

    def filter_queryset(self, queryset):
        if self.action != "list":
            return queryset
        query = OrderListQuerySerializer(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        if wanted := query.validated_data.get("status"):
            queryset = queryset.filter(status=wanted)
        if day := query.validated_data.get("date"):
            start = datetime.combine(day, datetime.min.time(), tzinfo=restaurant_tz())
            queryset = queryset.filter(
                created_at__gte=start, created_at__lt=start + timedelta(days=1)
            )
        return queryset

    def _fresh(self, pk):
        return self.get_queryset().get(pk=pk)

    @extend_schema(
        summary="Orders, newest first (staff and managers)",
        parameters=[OrderListQuerySerializer],
        responses={
            200: OrderSerializer(many=True),
            400: OpenApiResponse(description="Bad status or date."),
            **STAFF_ERRORS,
        },
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(
        summary="One order with items, total and status history (staff and managers)",
        responses={200: OrderSerializer, **STAFF_ERRORS, 404: NOT_FOUND},
    )
    def retrieve(self, request, *args, **kwargs):
        return super().retrieve(request, *args, **kwargs)

    @extend_schema(
        summary="Place an order (staff and managers)",
        description=(
            "Only active dishes, on an active table; the same dish twice is merged. "
            "Every ingredient the whole order needs is locked and checked first. If any "
            "is short, the answer is 409 listing each short ingredient and nothing "
            "changes. Otherwise the stock is taken (one movement per ingredient) and each "
            "item keeps the menu price it was ordered at."
        ),
        request=OrderCreateSerializer,
        responses={
            201: OrderSerializer,
            400: OpenApiResponse(
                description="Bad table_id or items: unknown or inactive table or dish, "
                "empty list, or a quantity outside 1-100."
            ),
            **STAFF_ERRORS,
            409: OpenApiResponse(NotEnoughStockSerializer, description="Not enough stock."),
        },
    )
    def create(self, request):
        body = OrderCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        try:
            order = place_order(
                table=body.validated_data["table"],
                lines=body.validated_data["items"],
                by=request.user,
            )
        except NotEnoughStock as exc:
            data = {"detail": str(exc), "shortages": exc.shortages}
            return Response(NotEnoughStockSerializer(data).data, status=status.HTTP_409_CONFLICT)
        return Response(OrderSerializer(self._fresh(order.pk)).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        summary="Move an order along (staff and managers)",
        description=(
            "placed → preparing or cancelled; preparing → served; served → paid (sets "
            "paid_at). Cancelling gives back exactly the stock the order took. Any other "
            "move is 400 with allowed_moves."
        ),
        request=OrderStatusInSerializer,
        responses={
            200: OrderSerializer,
            400: OpenApiResponse(
                description="Not allowed from the current status (see allowed_moves), "
                "or an unknown status."
            ),
            **STAFF_ERRORS,
            404: NOT_FOUND,
        },
    )
    @action(detail=True, methods=["post"], serializer_class=OrderStatusInSerializer)
    def status(self, request, pk=None):
        body = OrderStatusInSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        order = workflow.move(
            int(pk),
            body.validated_data["status"],
            by=request.user,
            note=body.validated_data["note"],
        )
        return Response(OrderSerializer(self._fresh(order.pk)).data)
