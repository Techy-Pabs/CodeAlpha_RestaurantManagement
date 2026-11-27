from datetime import datetime, timedelta

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsCustomer, IsStaffOrManager
from config.exceptions import BadRequest, InvalidMove

from . import booking
from .models import Reservation, ReservationStatus
from .serializers import (
    AvailabilityQuerySerializer,
    AvailabilitySerializer,
    ReservationCreateSerializer,
    ReservationListQuerySerializer,
    ReservationSerializer,
    ReservationStatusSerializer,
    StaffReservationSerializer,
)

R = ReservationStatus

# What staff may do with a reservation once it has started.
STAFF_MOVES = {R.BOOKED: (R.COMPLETED, R.NO_SHOW)}

NOT_STARTED = "This reservation hasn't started yet. Mark it once the start time has passed."
ALREADY_STARTED = "This reservation has already started, so it can't be cancelled."

UNAUTHENTICATED = OpenApiResponse(description="Not logged in.")
NOT_FOUND = OpenApiResponse(description="Reservation not found.")


def _slot(start, tables):
    return {
        "time": f"{timezone.localtime(start, booking.restaurant_tz()):%H:%M}",
        "starts_at": start,
        "ends_at": start + booking.duration(),
        "tables": tables,
    }


class AvailabilityView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        summary="Free tables for a party (public)",
        description=(
            "With `time`: the free active tables that seat the party at that start, "
            "smallest first (one slot, possibly with no tables). Without `time`: every "
            "start slot that day with at least one such table. Slots that are in the "
            "past, too soon (MIN_LEAD_MINUTES) or too far ahead (MAX_DAYS_AHEAD) are "
            "left out."
        ),
        parameters=[AvailabilityQuerySerializer],
        responses={
            200: AvailabilitySerializer,
            400: OpenApiResponse(
                description="Missing or bad date/party_size/time, a past date or time, "
                "too far ahead, or a time off the slot grid or outside opening hours."
            ),
        },
    )
    def get(self, request):
        query = AvailabilityQuerySerializer(data=request.query_params)
        query.is_valid(raise_exception=True)
        day, party_size = query.validated_data["date"], query.validated_data["party_size"]

        if "starts_at" in query.validated_data:
            starts = [query.validated_data["starts_at"]]
            keep_empty = True
        else:
            now = timezone.now()
            starts = [s for s in booking.day_slots(day) if booking.start_error(s, now) is None]
            keep_empty = False

        free = booking.free_tables_at(starts, party_size)
        slots = [_slot(start, free[start]) for start in starts if keep_empty or free[start]]
        data = {
            "date": day,
            "party_size": party_size,
            "duration_minutes": int(booking.duration().total_seconds() // 60),
            "slots": slots,
        }
        return Response(AvailabilitySerializer(data).data)


class ReservationViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """Book a table (customers); see and close reservations (staff and managers)."""

    lookup_value_regex = r"\d+"

    def get_permissions(self):
        if self.action == "create":
            return [IsCustomer()]
        return [IsStaffOrManager()]

    def get_serializer_class(self):
        if self.action == "create":
            return ReservationCreateSerializer
        if self.action == "status":
            return ReservationStatusSerializer
        return StaffReservationSerializer

    def get_queryset(self):
        return Reservation.objects.select_related("table", "customer").order_by("starts_at", "pk")

    @extend_schema(
        summary="All reservations (staff and managers)",
        parameters=[ReservationListQuerySerializer],
        responses={
            200: StaffReservationSerializer(many=True),
            400: OpenApiResponse(description="Bad date or status."),
            401: UNAUTHENTICATED,
            403: OpenApiResponse(description="Not staff or a manager."),
        },
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    def filter_queryset(self, queryset):
        query = ReservationListQuerySerializer(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        if day := query.validated_data.get("date"):
            # A restaurant-time day, not a UTC one.
            start = datetime.combine(day, datetime.min.time(), tzinfo=booking.restaurant_tz())
            queryset = queryset.filter(
                starts_at__gte=start, starts_at__lt=start + timedelta(days=1)
            )
        if wanted := query.validated_data.get("status"):
            queryset = queryset.filter(status=wanted)
        return queryset

    @extend_schema(
        summary="Book a table (customers)",
        description=(
            "Gives the smallest free active table that seats the party. starts_at must be "
            "on a slot boundary within opening hours, at least MIN_LEAD_MINUTES ahead and "
            "at most MAX_DAYS_AHEAD days ahead. The reservation lasts "
            "DEFAULT_DURATION_MINUTES."
        ),
        request=ReservationCreateSerializer,
        responses={
            201: ReservationSerializer,
            400: OpenApiResponse(description="Bad party_size, starts_at or note."),
            401: UNAUTHENTICATED,
            403: OpenApiResponse(description="Not a customer."),
            409: OpenApiResponse(description="No table available at that time."),
        },
    )
    def create(self, request):
        body = ReservationCreateSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        reservation = booking.book_table(customer=request.user, **body.validated_data)
        return Response(ReservationSerializer(reservation).data, status=status.HTTP_201_CREATED)

    @extend_schema(
        summary="Mark a reservation completed or no-show (staff and managers)",
        description="Only a booked reservation, and only once its start time has passed.",
        request=ReservationStatusSerializer,
        responses={
            200: StaffReservationSerializer,
            400: OpenApiResponse(
                description="Not booked any more (allowed_moves lists what is possible), "
                "a status other than completed/no_show, or not started yet."
            ),
            401: UNAUTHENTICATED,
            403: OpenApiResponse(description="Not staff or a manager."),
            404: NOT_FOUND,
        },
    )
    @action(detail=True, methods=["post"])
    def status(self, request, pk=None):
        body = ReservationStatusSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        wanted = body.validated_data["status"]
        with transaction.atomic():
            reservation = get_object_or_404(
                Reservation.objects.select_for_update(of=("self",)).select_related(
                    "table", "customer"
                ),
                pk=pk,
            )
            allowed = tuple(str(s) for s in STAFF_MOVES.get(reservation.status, ()))
            if wanted not in allowed:
                raise InvalidMove("reservation", reservation.status, wanted, allowed)
            if timezone.now() < reservation.starts_at:
                raise BadRequest(NOT_STARTED)
            reservation.status = wanted
            reservation.save(update_fields=["status"])
        return Response(StaffReservationSerializer(reservation).data)


class MyReservationViewSet(mixins.ListModelMixin, viewsets.GenericViewSet):
    """The logged-in user's own reservations."""

    serializer_class = ReservationSerializer
    permission_classes = [IsAuthenticated]
    lookup_value_regex = r"\d+"

    def get_queryset(self):
        return (
            Reservation.objects.filter(customer=self.request.user)
            .select_related("table")
            .order_by("-starts_at", "-pk")
        )

    @extend_schema(
        summary="My reservations, latest start first",
        responses={200: ReservationSerializer(many=True), 401: UNAUTHENTICATED},
    )
    def list(self, request, *args, **kwargs):
        return super().list(request, *args, **kwargs)

    @extend_schema(
        summary="Cancel one of my reservations",
        description="Only your own, only while booked, and only before it starts.",
        request=None,
        responses={
            200: ReservationSerializer,
            400: OpenApiResponse(description="Not booked any more, or already started."),
            401: UNAUTHENTICATED,
            404: OpenApiResponse(description="Not found, or not your reservation."),
        },
    )
    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        with transaction.atomic():
            reservation = get_object_or_404(
                self.get_queryset().select_for_update(of=("self",)), pk=pk
            )
            if reservation.status != R.BOOKED:
                raise InvalidMove("reservation", reservation.status, R.CANCELLED, ())
            if timezone.now() >= reservation.starts_at:
                raise BadRequest(ALREADY_STARTED)
            reservation.status = R.CANCELLED
            reservation.save(update_fields=["status"])
        return Response(ReservationSerializer(reservation).data)
