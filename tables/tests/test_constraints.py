"""Every database rule on Table and Reservation rejects bad data.

Each bad write runs inside transaction.atomic() so the failed statement
doesn't break the rest of the test's transaction.
"""

from contextlib import contextmanager
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, connection, transaction
from django.db.models import ProtectedError

from tables.models import DOUBLE_BOOKED, Reservation, ReservationStatus, Table

pytestmark = pytest.mark.django_db

LAGOS = ZoneInfo("Africa/Lagos")
SEVEN_PM = datetime(2026, 12, 24, 19, 0, tzinfo=LAGOS)
TWO_HOURS = timedelta(hours=2)


def book(customer, table, starts_at=SEVEN_PM, ends_at=None, **overrides):
    data = {
        "customer": customer,
        "table": table,
        "party_size": 2,
        "starts_at": starts_at,
        "ends_at": ends_at or starts_at + TWO_HOURS,
    }
    data.update(overrides)
    return Reservation.objects.create(**data)


@contextmanager
def rejected(constraint_name):
    """The statement inside must fail with this named database constraint."""
    with pytest.raises(IntegrityError, match=constraint_name), transaction.atomic():
        yield


# --- btree_gist ---------------------------------------------------------------


def test_btree_gist_extension_is_installed():
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1 FROM pg_extension WHERE extname = 'btree_gist'")
        assert cursor.fetchone() == (1,)


# --- Table --------------------------------------------------------------------


def test_table_defaults(table):
    assert table.is_active is True


def test_db_rejects_duplicate_table_number(table):
    with rejected("tables_table_number_key"):
        Table.objects.create(number=1, seats=2)


def test_db_rejects_table_number_zero():
    with rejected("table_number_positive"):
        Table.objects.create(number=0, seats=2)


@pytest.mark.parametrize("seats", [0, 21])
def test_db_rejects_seats_outside_1_to_20(seats):
    with rejected("table_seats_1_to_20"):
        Table.objects.create(number=5, seats=seats)


@pytest.mark.parametrize("seats", [1, 20])
def test_seat_limits_are_inclusive(seats):
    assert Table.objects.create(number=5, seats=seats).pk


def test_table_with_reservations_cannot_be_deleted(customer, table):
    book(customer, table)
    with pytest.raises(ProtectedError):
        table.delete()


def test_customer_with_reservations_cannot_be_deleted(customer, table):
    """History is kept: deactivate the account (is_active=False) instead."""
    book(customer, table)
    with pytest.raises(ProtectedError):
        customer.delete()
    assert Reservation.objects.filter(customer=customer).count() == 1


def test_customer_without_reservations_can_be_deleted(customer):
    customer.delete()
    assert not type(customer).objects.filter(pk=customer.pk).exists()


# --- Reservation: simple checks -----------------------------------------------


def test_reservation_defaults(customer, table):
    reservation = book(customer, table)
    assert reservation.status == ReservationStatus.BOOKED
    assert reservation.note == ""
    assert reservation.created_at is not None


def test_db_rejects_party_size_zero(customer, table):
    with rejected("reservation_party_size_min_1"):
        book(customer, table, party_size=0)


@pytest.mark.parametrize("length", [timedelta(0), -timedelta(minutes=30)])
def test_db_rejects_end_not_after_start(customer, table, length):
    with rejected("reservation_ends_after_starts"):
        book(customer, table, ends_at=SEVEN_PM + length)


def test_db_rejects_unknown_status(customer, table):
    with rejected("reservation_status_valid"):
        book(customer, table, status="pending")


def test_db_rejects_note_over_300_characters(customer, table):
    with pytest.raises(Exception, match="value too long"), transaction.atomic():
        book(customer, table, note="x" * 301)


# --- Reservation: no double booking (exclusion constraint) --------------------


def test_db_rejects_overlapping_booking_on_same_table(customer, table):
    book(customer, table)  # 19:00-21:00
    with rejected("reservation_no_overlap_per_table"):
        book(customer, table, starts_at=SEVEN_PM + timedelta(hours=1))  # 20:00-22:00


@pytest.mark.parametrize(
    ("start_offset", "length"),
    [
        (timedelta(0), TWO_HOURS),  # exactly the same time
        (timedelta(minutes=30), timedelta(minutes=30)),  # inside the first one
        (-timedelta(hours=1), timedelta(hours=4)),  # wraps around the first one
        (-timedelta(hours=1), timedelta(hours=1, minutes=1)),  # one minute of overlap
    ],
)
def test_db_rejects_every_kind_of_overlap(customer, table, start_offset, length):
    book(customer, table)
    starts_at = SEVEN_PM + start_offset
    with rejected("reservation_no_overlap_per_table"):
        book(customer, table, starts_at=starts_at, ends_at=starts_at + length)


def test_same_time_on_a_different_table_is_allowed(customer, table, other_table):
    book(customer, table)
    assert book(customer, other_table).pk


def test_back_to_back_bookings_are_allowed(customer, table):
    """[starts_at, ends_at): 21:00 is not part of a 19:00-21:00 booking."""
    first = book(customer, table)  # 19:00-21:00
    after = book(customer, table, starts_at=first.ends_at)  # 21:00-23:00
    before = book(customer, table, starts_at=SEVEN_PM - TWO_HOURS, ends_at=SEVEN_PM)
    assert Reservation.objects.filter(table=table).count() == 3
    assert after.starts_at == first.ends_at and before.ends_at == first.starts_at


@pytest.mark.parametrize(
    "status",
    [ReservationStatus.CANCELLED, ReservationStatus.COMPLETED, ReservationStatus.NO_SHOW],
)
def test_overlap_with_a_non_booked_reservation_is_allowed(customer, table, status):
    """Only BOOKED reservations hold the table."""
    book(customer, table, status=status)
    assert book(customer, table).pk


def test_cancelling_frees_the_slot(customer, table):
    first = book(customer, table)
    first.status = ReservationStatus.CANCELLED
    first.save()
    assert book(customer, table).pk


def test_cancelled_booking_cannot_be_rebooked_over_a_new_one(customer, table):
    """Turning a cancelled reservation back to BOOKED is checked too."""
    old = book(customer, table, status=ReservationStatus.CANCELLED)
    book(customer, table)
    old.status = ReservationStatus.BOOKED
    with rejected("reservation_no_overlap_per_table"):
        old.save()


def test_overlap_is_compared_in_absolute_time(customer, table):
    """19:00 Lagos is 18:00 UTC: the same moment, so they overlap."""
    book(customer, table)
    with rejected("reservation_no_overlap_per_table"):
        book(customer, table, starts_at=datetime(2026, 12, 24, 18, 30, tzinfo=ZoneInfo("UTC")))


# --- model validation (what the admin form runs) ------------------------------


def test_model_validation_reports_double_booking(customer, table):
    book(customer, table)
    clash = Reservation(
        customer=customer,
        table=table,
        party_size=2,
        starts_at=SEVEN_PM,
        ends_at=SEVEN_PM + TWO_HOURS,
    )
    with pytest.raises(ValidationError, match=DOUBLE_BOOKED):
        clash.full_clean()


def test_end_before_start_reports_only_that_error(customer, table, caplog):
    """Postgres can't build tstzrange(end < start), so the overlap check is skipped.

    Without that, Django counts the failed overlap query as a clash and the
    form would also say "already booked", which isn't true.
    """
    book(customer, table)
    backwards = Reservation(
        customer=customer,
        table=table,
        party_size=2,
        starts_at=SEVEN_PM,
        ends_at=SEVEN_PM - TWO_HOURS,
    )
    with pytest.raises(ValidationError) as exc_info:
        backwards.full_clean()
    assert exc_info.value.messages == ["The reservation must end after it starts."]
    assert "database error" not in caplog.text


def test_str_shows_lagos_time(customer, table):
    reservation = book(customer, table)
    reservation.refresh_from_db()  # comes back from the database in UTC
    assert str(reservation) == "Table 1 (4 seats) for 2 at 2026-12-24 19:00"
