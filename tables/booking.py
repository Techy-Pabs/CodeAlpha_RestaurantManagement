"""Opening hours, start slots, free tables and booking a table.

Clock times are restaurant time (settings.TIME_ZONE, Africa/Lagos). The rules
come from settings (OPENING_TIME, SLOT_MINUTES and so on) and are read on
every call, so tests can change them with the settings fixture.

Availability and booking share one function, free_tables_at(), so what the
availability endpoint shows is exactly what booking will try. It always runs
two queries: the fitting tables, then the bookings in the time window.

Double booking is stopped by the database (the reservation_no_overlap_per_table
exclusion constraint), not by this code. Two customers can both see a table
as free; the second insert then fails and book_table() tries the next table.

Unlike a unique index, an exclusion constraint can also fail that second
insert with "deadlock detected": both inserts land, each then waits for the
other to finish, and Postgres cancels one of them. The other one goes ahead,
so for us that is the same as losing the table, and we try the next one.
"""

from collections import defaultdict
from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.utils import timezone

from config.exceptions import Conflict, constraint_name

from .models import Reservation, ReservationStatus, Table

BOOKED = ReservationStatus.BOOKED
OVERLAP_CONSTRAINT = "reservation_no_overlap_per_table"
DEADLOCK_DETECTED = "40P01"  # Postgres SQLSTATE

NO_TABLE = "No table available at that time"
IN_PAST = "That time has already passed."
DATE_IN_PAST = "That date has already passed."


def restaurant_tz():
    return timezone.get_default_timezone()


def duration():
    return timedelta(minutes=settings.DEFAULT_DURATION_MINUTES)


def _fmt(moment):
    return f"{moment:%H:%M}"


def day_slots(day):
    """Every start time on `day`, as aware datetimes, earliest first.

    From OPENING_TIME, every SLOT_MINUTES, as long as the reservation still
    ends by CLOSING_TIME.
    """
    tz = restaurant_tz()
    start = datetime.combine(day, settings.OPENING_TIME, tzinfo=tz)
    closing = datetime.combine(day, settings.CLOSING_TIME, tzinfo=tz)
    step = timedelta(minutes=settings.SLOT_MINUTES)
    slots = []
    while start + duration() <= closing:
        slots.append(start)
        start += step
    return slots


def latest_date(now=None):
    """The last restaurant-time date anyone may book for."""
    now = now or timezone.now()
    return timezone.localtime(now + timedelta(days=settings.MAX_DAYS_AHEAD), restaurant_tz()).date()


def too_far_message():
    return f"You can book at most {settings.MAX_DAYS_AHEAD} days ahead."


def date_error(day, now=None):
    """Why nobody can book on `day` at all, or None."""
    now = now or timezone.now()
    if day < timezone.localtime(now, restaurant_tz()).date():
        return DATE_IN_PAST
    if day > latest_date(now):
        return too_far_message()
    return None


def start_error(starts_at, now=None):
    """Why a reservation can't start at `starts_at`, or None if it can."""
    now = now or timezone.now()
    if starts_at <= now:
        return IN_PAST
    if starts_at < now + timedelta(minutes=settings.MIN_LEAD_MINUTES):
        return f"Book at least {settings.MIN_LEAD_MINUTES} minutes ahead."
    if starts_at > now + timedelta(days=settings.MAX_DAYS_AHEAD):
        return too_far_message()

    local = timezone.localtime(starts_at, restaurant_tz())
    slots = day_slots(local.date())
    if not slots or local < slots[0] or local > slots[-1]:
        opening = settings.OPENING_TIME
        return (
            f"Reservations start between {opening:%H:%M} and "
            f"{_fmt(slots[-1]) if slots else opening.strftime('%H:%M')}, "
            f"so they end by closing time ({settings.CLOSING_TIME:%H:%M})."
        )
    if local not in slots:
        example = ", ".join(_fmt(s) for s in slots[:2])
        return (
            f"Reservations start every {settings.SLOT_MINUTES} minutes from "
            f"{settings.OPENING_TIME:%H:%M} ({example}, ...)."
        )
    return None


def free_tables_at(starts, party_size):
    """{start: [free active tables seating party_size, smallest first]}.

    Always two queries, however many start times, tables or bookings.
    """
    if not starts:
        return {}
    length = duration()
    window_start, window_end = min(starts), max(starts) + length
    tables = list(
        Table.objects.filter(is_active=True, seats__gte=party_size).order_by("seats", "number")
    )
    busy = defaultdict(list)
    bookings = Reservation.objects.filter(
        status=BOOKED,
        table__is_active=True,
        table__seats__gte=party_size,
        starts_at__lt=window_end,
        ends_at__gt=window_start,
    ).values_list("table_id", "starts_at", "ends_at")
    for table_id, booked_from, booked_to in bookings:
        busy[table_id].append((booked_from, booked_to))

    def is_free(table, start, end):
        # Same rule as the constraint: [start, end) ranges overlap.
        return not any(b_from < end and b_to > start for b_from, b_to in busy[table.id])

    return {
        start: [table for table in tables if is_free(table, start, start + length)]
        for start in starts
    }


def book_table(*, customer, party_size, starts_at, note=""):
    """Reserve the smallest free table that fits, or raise Conflict (409).

    If another booking takes a table between our read and our insert, the
    exclusion constraint rejects the insert and we try the next table.
    """
    ends_at = starts_at + duration()
    for table in free_tables_at([starts_at], party_size)[starts_at]:
        try:
            # Savepoint: a rejected insert mustn't break the outer transaction.
            with transaction.atomic():
                return Reservation.objects.create(
                    customer=customer,
                    table=table,
                    party_size=party_size,
                    starts_at=starts_at,
                    ends_at=ends_at,
                    note=note,
                )
        except IntegrityError as exc:
            if constraint_name(exc) != OVERLAP_CONSTRAINT:
                raise
        except OperationalError as exc:
            # The transaction holds just this one insert, so a deadlock can
            # only be the exclusion check racing another booking.
            if getattr(exc.__cause__, "sqlstate", None) != DEADLOCK_DETECTED:
                raise
    raise Conflict(NO_TABLE)
