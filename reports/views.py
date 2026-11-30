from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsManager

from . import queries
from .serializers import (
    MAX_DAYS,
    DateRangeQuerySerializer,
    SalesReportSerializer,
    StockAlertsSerializer,
    TopItemsQuerySerializer,
    TopItemsReportSerializer,
)

MANAGER_ERRORS = {
    401: OpenApiResponse(description="Not logged in."),
    403: OpenApiResponse(description="Not a manager."),
}
BAD_RANGE = OpenApiResponse(
    description=f"Bad date, `from` after `to`, or a range longer than {MAX_DAYS} days."
)


class SalesReportView(APIView):
    permission_classes = [IsManager]

    @extend_schema(
        summary="Sales per day (managers)",
        description=(
            "Paid orders, revenue and average order value for each day from `from` to "
            "`to`, plus totals. Days are Lagos days and an order counts on the day it "
            "was paid. Revenue uses the price each dish was ordered at."
        ),
        parameters=[DateRangeQuerySerializer],
        responses={200: SalesReportSerializer, 400: BAD_RANGE, **MANAGER_ERRORS},
    )
    def get(self, request):
        query = DateRangeQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        report = queries.sales(query.validated_data["from"], query.validated_data["to"])
        return Response(SalesReportSerializer(report).data)


class TopItemsReportView(APIView):
    permission_classes = [IsManager]

    @extend_schema(
        summary="Best-selling dishes (managers)",
        description=(
            "Dishes from orders paid between `from` and `to` (Lagos days), with "
            "quantity sold, revenue and the number of orders. Ranked by quantity "
            "unless `by=revenue`."
        ),
        parameters=[TopItemsQuerySerializer],
        responses={
            200: TopItemsReportSerializer,
            400: OpenApiResponse(description=f"{BAD_RANGE.description} Or a bad limit or by."),
            **MANAGER_ERRORS,
        },
    )
    def get(self, request):
        query = TopItemsQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        data = query.validated_data
        report = queries.top_items(data["from"], data["to"], data["limit"], data["by"])
        return Response(TopItemsReportSerializer(report).data)


class StockAlertsView(APIView):
    permission_classes = [IsManager]

    @extend_schema(
        summary="Low stock and unavailable dishes (managers)",
        description=(
            "Ingredients at or below their low-stock threshold, and active dishes "
            "that can't be made right now, each with the ingredients that are short."
        ),
        responses={200: StockAlertsSerializer, **MANAGER_ERRORS},
    )
    def get(self, request):
        return Response(StockAlertsSerializer(queries.stock_alerts()).data)
