from django.conf import settings
from django.contrib.postgres.constraints import ExclusionConstraint
from django.contrib.postgres.fields import DateTimeRangeField, RangeBoundary, RangeOperators
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Func, Q
from django.utils import timezone

MAX_SEATS = 20

DOUBLE_BOOKED = "This table is already booked for part of that time."
ENDS_BEFORE_START = "The reservation must end after it starts."


class TsTzRange(Func):
    """SQL tstzrange(start, end, bounds): a timestamp-with-time-zone range."""

    function = "TSTZRANGE"
    output_field = DateTimeRangeField()


class Table(models.Model):
    number = models.PositiveIntegerField(unique=True)
    seats = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(MAX_SEATS)]
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["number"]
        constraints = [
            # PositiveIntegerField already allows 0; table numbers start at 1.
            models.CheckConstraint(condition=Q(number__gte=1), name="table_number_positive"),
            models.CheckConstraint(
                condition=Q(seats__gte=1, seats__lte=MAX_SEATS),
                name="table_seats_1_to_20",
                violation_error_message=f"A table seats between 1 and {MAX_SEATS} people.",
            ),
        ]

    def __str__(self):
        return f"Table {self.number} ({self.seats} seats)"


class ReservationStatus(models.TextChoices):
    BOOKED = "booked", "Booked"
    CANCELLED = "cancelled", "Cancelled"
    COMPLETED = "completed", "Completed"
    NO_SHOW = "no_show", "No-show"


class Reservation(models.Model):
    # PROTECT: a customer with booking history can't be deleted (deactivate
    # the account instead), so past reservations are never silently erased.
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="reservations"
    )
    # PROTECT: a table with booking history can't be deleted (deactivate it).
    table = models.ForeignKey(Table, on_delete=models.PROTECT, related_name="reservations")
    party_size = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    status = models.CharField(
        max_length=20, choices=ReservationStatus.choices, default=ReservationStatus.BOOKED
    )
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["starts_at"]
        indexes = [models.Index(fields=["customer", "starts_at"])]
        constraints = [
            models.CheckConstraint(
                condition=Q(party_size__gte=1), name="reservation_party_size_min_1"
            ),
            models.CheckConstraint(
                condition=Q(ends_at__gt=F("starts_at")),
                name="reservation_ends_after_starts",
                violation_error_message=ENDS_BEFORE_START,
            ),
            models.CheckConstraint(
                condition=Q(status__in=ReservationStatus.values),
                name="reservation_status_valid",
            ),
            # No two BOOKED reservations for the same table may overlap in time.
            # Ranges are [starts_at, ends_at): the end moment is not included,
            # so one booking may start exactly when the previous one ends.
            # Needs the btree_gist extension (tables/migrations/0001) so a GiST
            # index can compare table_id with "=".
            ExclusionConstraint(
                name="reservation_no_overlap_per_table",
                expressions=[
                    (TsTzRange("starts_at", "ends_at", RangeBoundary()), RangeOperators.OVERLAPS),
                    ("table", RangeOperators.EQUAL),
                ],
                condition=Q(status=ReservationStatus.BOOKED),
                violation_error_message=DOUBLE_BOOKED,
            ),
        ]

    def __str__(self):
        starts = timezone.localtime(self.starts_at)  # Lagos time, not UTC
        return f"{self.table} for {self.party_size} at {starts:%Y-%m-%d %H:%M}"

    def get_constraints(self):
        # Model validation (the admin form) checks the overlap with a query that
        # builds tstzrange(starts_at, ends_at). Postgres raises an error if the
        # end is before the start, and Django treats that error as "violated",
        # so the form would also say "already booked" when it isn't. Leave the
        # overlap check out then: reservation_ends_after_starts reports it.
        if self.starts_at and self.ends_at and self.ends_at < self.starts_at:
            return [
                (model, [c for c in constraints if not isinstance(c, ExclusionConstraint)])
                for model, constraints in super().get_constraints()
            ]
        return super().get_constraints()
