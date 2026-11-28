"""Booking, my reservations, cancelling, and the staff side."""

from datetime import UTC, timedelta

import pytest
from django.db import OperationalError
from django.urls import reverse
from psycopg import errors

from tables import booking
from tables.models import Reservation, ReservationStatus

from .conftest import LAGOS, NOW, TODAY, TOMORROW, at, client_for, freeze, make_table, reserve

pytestmark = pytest.mark.django_db

RESERVATIONS = reverse("tables:reservation-list")
MINE = reverse("tables:my-reservation-list")
SEVEN_PM = at(TOMORROW, "19:00")


def cancel_url(pk):
    return reverse("tables:my-reservation-cancel", args=[pk])


def status_url(pk):
    return reverse("tables:reservation-status", args=[pk])


def book(client, starts_at=SEVEN_PM, party_size=2, **extra):
    body = {"party_size": party_size, "starts_at": starts_at.isoformat(), **extra}
    return client.post(RESERVATIONS, body, format="json")


@pytest.fixture
def other_customer(django_user_model):
    return django_user_model.objects.create_user(
        username="bola", email="bola@example.com", password="x", role="customer"
    )


# --- POST /api/reservations/: who may book ------------------------------------


def test_anonymous_cannot_book(api_client):
    make_table(1, 4)
    assert book(api_client).status_code == 401


@pytest.mark.parametrize("who", ["staff_member", "manager"])
def test_only_customers_can_book(request, who):
    make_table(1, 4)
    response = book(client_for(request.getfixturevalue(who)))
    assert response.status_code == 403
    assert response.data["detail"] == "Only customers can do this."


# --- POST /api/reservations/: the happy path ----------------------------------


def test_customer_books_the_smallest_fitting_table(customer):
    make_table(1, 8)
    make_table(2, 2)  # too small for 3
    small_enough = make_table(3, 4)
    make_table(4, 4, is_active=False)

    response = book(client_for(customer), party_size=3, note="Window seat, please")

    assert response.status_code == 201
    assert response.data["table"] == {"id": small_enough.id, "number": 3, "seats": 4}
    assert response.data["starts_at"] == "2026-12-02T19:00:00+01:00"
    assert response.data["ends_at"] == "2026-12-02T20:30:00+01:00"
    assert response.data["status"] == "booked"
    assert response.data["note"] == "Window seat, please"
    saved = Reservation.objects.get(pk=response.data["id"])
    assert saved.customer == customer and saved.party_size == 3


def test_a_time_without_offset_is_lagos_time(customer):
    make_table(1, 4)
    response = client_for(customer).post(
        RESERVATIONS, {"party_size": 2, "starts_at": "2026-12-02T19:00:00"}, format="json"
    )
    assert response.status_code == 201
    assert Reservation.objects.get().starts_at == SEVEN_PM


def test_a_utc_time_on_the_slot_grid_is_accepted(customer):
    make_table(1, 4)
    response = book(client_for(customer), starts_at=SEVEN_PM.astimezone(UTC))
    assert response.status_code == 201
    assert response.data["starts_at"] == "2026-12-02T19:00:00+01:00"


def test_second_booking_at_the_same_time_gets_the_next_table(customer, other_customer):
    first, second = make_table(1, 2), make_table(2, 4)
    assert book(client_for(customer)).data["table"]["id"] == first.id
    assert book(client_for(other_customer)).data["table"]["id"] == second.id


def test_full_house_is_409(customer, other_customer):
    make_table(1, 4)
    assert book(client_for(customer)).status_code == 201
    response = book(client_for(other_customer), starts_at=SEVEN_PM + timedelta(minutes=30))
    assert response.status_code == 409
    assert response.data["detail"] == "No table available at that time"


def test_no_table_big_enough_is_409(customer):
    make_table(1, 4)
    response = book(client_for(customer), party_size=6)
    assert response.status_code == 409
    assert response.data["detail"] == "No table available at that time"


def test_back_to_back_bookings_share_a_table(customer, other_customer):
    table = make_table(1, 4)
    assert book(client_for(customer)).data["table"]["id"] == table.id
    later = book(client_for(other_customer), starts_at=SEVEN_PM - timedelta(minutes=90))
    assert later.status_code == 201
    assert later.data["table"]["id"] == table.id


def test_constraint_clash_moves_on_to_the_next_table(customer, other_customer, monkeypatch):
    """Someone took the first table after we read it: the insert fails, we try the next."""
    taken, spare = make_table(1, 2), make_table(2, 4)
    reserve(other_customer, taken, SEVEN_PM)
    monkeypatch.setattr(booking, "free_tables_at", lambda starts, size: {starts[0]: [taken, spare]})

    response = book(client_for(customer))

    assert response.status_code == 201
    assert response.data["table"]["id"] == spare.id


def test_constraint_clash_on_the_last_table_is_409(customer, other_customer, monkeypatch):
    taken = make_table(1, 2)
    reserve(other_customer, taken, SEVEN_PM)
    monkeypatch.setattr(booking, "free_tables_at", lambda starts, size: {starts[0]: [taken]})

    response = book(client_for(customer))

    assert response.status_code == 409
    assert response.data["detail"] == "No table available at that time"
    assert Reservation.objects.count() == 1


def _failing_create(exc):
    def create(**kwargs):
        raise exc

    return create


def _deadlock():
    try:
        raise errors.DeadlockDetected("deadlock detected")
    except errors.DeadlockDetected as cause:
        try:
            raise OperationalError("deadlock detected") from cause
        except OperationalError as exc:
            return exc


def test_deadlock_on_the_exclusion_check_moves_on_to_the_next_table(customer, monkeypatch):
    """Postgres may cancel one of two clashing inserts as a deadlock: same as losing the table."""
    first, spare = make_table(1, 2), make_table(2, 4)
    real_create = Reservation.objects.create
    calls = []

    def create(**kwargs):
        calls.append(kwargs["table"])
        if kwargs["table"] == first:
            raise _deadlock()
        return real_create(**kwargs)

    monkeypatch.setattr(Reservation.objects, "create", create)
    response = book(client_for(customer))
    assert response.status_code == 201
    assert response.data["table"]["id"] == spare.id
    assert calls == [first, spare]


def test_other_database_errors_are_not_swallowed(customer, monkeypatch):
    make_table(1, 4)
    monkeypatch.setattr(
        Reservation.objects, "create", _failing_create(OperationalError("server closed"))
    )
    with pytest.raises(OperationalError):
        book(client_for(customer))


# --- POST /api/reservations/: validation --------------------------------------


def test_party_size_and_starts_at_are_required(customer):
    response = client_for(customer).post(RESERVATIONS, {}, format="json")
    assert response.status_code == 400
    assert set(response.data) == {"party_size", "starts_at"}


@pytest.mark.parametrize("party_size", [0, 21, "lots"])
def test_bad_party_size_is_400(customer, party_size):
    make_table(1, 4)
    response = book(client_for(customer), party_size=party_size)
    assert response.status_code == 400
    assert "party_size" in response.data


@pytest.mark.parametrize(
    ("starts_at", "message"),
    [
        (at(TODAY, "13:00"), "That time has already passed."),
        (at(TODAY, "15:00"), "Book at least 60 minutes ahead."),
        (NOW + timedelta(days=30, minutes=20), "You can book at most 30 days ahead."),
        (at(TOMORROW, "10:30"), "Reservations start between 11:00 and 20:30"),
        (at(TOMORROW, "20:45"), "Reservations start between 11:00 and 20:30"),
        (at(TOMORROW, "21:00"), "Reservations start between 11:00 and 20:30"),
        (at(TOMORROW, "19:10"), "Reservations start every 30 minutes from 11:00"),
        (at(TOMORROW, "19:00") + timedelta(seconds=1), "Reservations start every 30 minutes"),
    ],
)
def test_unbookable_start_is_400(customer, starts_at, message):
    make_table(1, 4)
    response = book(client_for(customer), starts_at=starts_at)
    assert response.status_code == 400
    assert str(response.data["starts_at"][0]).startswith(message)
    assert not Reservation.objects.exists()


def test_bad_starts_at_format_is_400(customer):
    response = client_for(customer).post(
        RESERVATIONS, {"party_size": 2, "starts_at": "tomorrow at 7"}, format="json"
    )
    assert response.status_code == 400
    assert "starts_at" in response.data


def test_last_slot_and_furthest_day_are_allowed(customer):
    make_table(1, 4)
    client = client_for(customer)
    assert book(client, starts_at=at(TOMORROW, "20:30")).status_code == 201
    furthest = at((NOW + timedelta(days=30)).date(), "14:00")  # 30 days ahead is 14:10
    assert book(client, starts_at=furthest).status_code == 201


def test_exactly_min_lead_ahead_is_allowed(customer, monkeypatch):
    freeze(monkeypatch, at(TODAY, "14:30"))
    make_table(1, 4)
    assert book(client_for(customer), starts_at=at(TODAY, "15:30")).status_code == 201


def test_note_over_300_characters_is_400(customer):
    make_table(1, 4)
    response = book(client_for(customer), note="x" * 301)
    assert response.status_code == 400
    assert "note" in response.data


# --- GET /api/me/reservations/ ------------------------------------------------


def test_my_reservations_lists_only_mine_latest_first(customer, other_customer):
    table = make_table(1, 4)
    early = reserve(customer, table, at(TOMORROW, "12:00"))
    late = reserve(customer, table, at(TOMORROW, "19:00"))
    reserve(other_customer, table, at(TOMORROW, "15:00"))

    response = client_for(customer).get(MINE)

    assert response.status_code == 200
    assert [r["id"] for r in response.data["results"]] == [late.id, early.id]


def test_my_reservations_needs_login(api_client):
    assert api_client.get(MINE).status_code == 401


# --- POST /api/me/reservations/{id}/cancel/ -----------------------------------


def test_customer_cancels_own_booking_and_the_table_frees_up(customer, other_customer):
    table = make_table(1, 4)
    mine = reserve(customer, table, SEVEN_PM)

    response = client_for(customer).post(cancel_url(mine.pk))

    assert response.status_code == 200
    assert response.data["status"] == "cancelled"
    mine.refresh_from_db()
    assert mine.status == ReservationStatus.CANCELLED
    assert book(client_for(other_customer)).status_code == 201


def test_cannot_cancel_someone_elses_booking(customer, other_customer):
    theirs = reserve(other_customer, make_table(1, 4), SEVEN_PM)
    response = client_for(customer).post(cancel_url(theirs.pk))
    assert response.status_code == 404
    theirs.refresh_from_db()
    assert theirs.status == ReservationStatus.BOOKED


@pytest.mark.parametrize(
    "status", [ReservationStatus.CANCELLED, ReservationStatus.COMPLETED, ReservationStatus.NO_SHOW]
)
def test_only_a_booked_reservation_can_be_cancelled(customer, status):
    mine = reserve(customer, make_table(1, 4), SEVEN_PM, status=status)
    response = client_for(customer).post(cancel_url(mine.pk))
    assert response.status_code == 400
    assert response.data["current_status"] == status
    assert response.data["allowed_moves"] == []


def test_cannot_cancel_once_started(customer):
    started = reserve(customer, make_table(1, 4), at(TODAY, "14:00"))
    response = client_for(customer).post(cancel_url(started.pk))
    assert response.status_code == 400
    assert (
        response.data["detail"] == "This reservation has already started, so it can't be cancelled."
    )


def test_can_cancel_a_minute_before_the_start(customer, monkeypatch):
    mine = reserve(customer, make_table(1, 4), SEVEN_PM)
    freeze(monkeypatch, SEVEN_PM - timedelta(minutes=1))
    assert client_for(customer).post(cancel_url(mine.pk)).status_code == 200


def test_cancel_unknown_reservation_is_404(customer):
    assert client_for(customer).post(cancel_url(999)).status_code == 404


# --- GET /api/reservations/ (staff) -------------------------------------------


@pytest.mark.parametrize("who", ["staff_member", "manager"])
def test_staff_and_managers_list_all_reservations(request, who, customer, other_customer):
    table = make_table(1, 4)
    a = reserve(customer, table, at(TOMORROW, "12:00"))
    b = reserve(other_customer, table, at(TOMORROW, "19:00"))

    response = client_for(request.getfixturevalue(who)).get(RESERVATIONS)

    assert response.status_code == 200
    rows = response.data["results"]
    assert [r["id"] for r in rows] == [a.id, b.id]
    assert rows[0]["customer"] == {"id": customer.id, "username": "ada"}
    assert rows[0]["table"]["number"] == 1


def test_customers_cannot_list_all_reservations(customer):
    assert client_for(customer).get(RESERVATIONS).status_code == 403


def test_anonymous_cannot_list_reservations(api_client):
    assert api_client.get(RESERVATIONS).status_code == 401


def test_date_filter_uses_the_lagos_day(staff_member, customer):
    table = make_table(1, 4)
    # 00:30 Lagos on the 3rd is 23:30 UTC on the 2nd: it belongs to the 3rd.
    just_after_midnight = reserve(customer, table, at(TOMORROW + timedelta(days=1), "00:30"))
    reserve(customer, table, at(TOMORROW, "19:00"))
    response = client_for(staff_member).get(RESERVATIONS, {"date": "2026-12-03"})
    assert [r["id"] for r in response.data["results"]] == [just_after_midnight.id]


def test_status_filter(staff_member, customer):
    table = make_table(1, 4)
    reserve(customer, table, at(TOMORROW, "12:00"))
    gone = reserve(customer, table, at(TOMORROW, "12:00"), status=ReservationStatus.CANCELLED)
    response = client_for(staff_member).get(RESERVATIONS, {"status": "cancelled"})
    assert [r["id"] for r in response.data["results"]] == [gone.id]


@pytest.mark.parametrize(("param", "value"), [("date", "02-12-2026"), ("status", "pending")])
def test_bad_list_filter_is_400(staff_member, param, value):
    response = client_for(staff_member).get(RESERVATIONS, {param: value})
    assert response.status_code == 400
    assert param in response.data


def test_list_query_count_is_fixed(staff_member, customer, django_assert_num_queries):
    for n in range(1, 6):
        reserve(customer, make_table(n, 4), SEVEN_PM)
    with django_assert_num_queries(2):  # count for pagination, then the page
        client_for(staff_member).get(RESERVATIONS)


# --- POST /api/reservations/{id}/status/ (staff) ------------------------------


@pytest.fixture
def started(customer):
    return reserve(customer, make_table(1, 4), at(TODAY, "13:30"))


@pytest.mark.parametrize("new_status", ["completed", "no_show"])
@pytest.mark.parametrize("who", ["staff_member", "manager"])
def test_staff_close_a_started_reservation(request, who, started, new_status):
    client = client_for(request.getfixturevalue(who))
    response = client.post(status_url(started.pk), {"status": new_status}, format="json")
    assert response.status_code == 200
    assert response.data["status"] == new_status
    started.refresh_from_db()
    assert started.status == new_status


def test_cannot_close_before_the_start_time(staff_member, customer):
    upcoming = reserve(customer, make_table(1, 4), SEVEN_PM)
    response = client_for(staff_member).post(
        status_url(upcoming.pk), {"status": "completed"}, format="json"
    )
    assert response.status_code == 400
    assert "hasn't started yet" in response.data["detail"]
    upcoming.refresh_from_db()
    assert upcoming.status == ReservationStatus.BOOKED


def test_exactly_at_the_start_time_is_allowed(staff_member, customer, monkeypatch):
    upcoming = reserve(customer, make_table(1, 4), SEVEN_PM)
    freeze(monkeypatch, SEVEN_PM)
    response = client_for(staff_member).post(
        status_url(upcoming.pk), {"status": "no_show"}, format="json"
    )
    assert response.status_code == 200


@pytest.mark.parametrize("wanted", ["cancelled", "booked"])
def test_staff_can_only_choose_completed_or_no_show(staff_member, started, wanted):
    response = client_for(staff_member).post(
        status_url(started.pk), {"status": wanted}, format="json"
    )
    assert response.status_code == 400
    assert response.data["allowed_moves"] == ["completed", "no_show"]


def test_a_closed_reservation_cannot_move_again(staff_member, started):
    client = client_for(staff_member)
    assert client.post(status_url(started.pk), {"status": "completed"}).status_code == 200
    response = client.post(status_url(started.pk), {"status": "no_show"}, format="json")
    assert response.status_code == 400
    assert response.data["current_status"] == "completed"
    assert response.data["allowed_moves"] == []


def test_unknown_status_value_is_400(staff_member, started):
    response = client_for(staff_member).post(
        status_url(started.pk), {"status": "eaten"}, format="json"
    )
    assert response.status_code == 400
    assert "status" in response.data


def test_customer_cannot_change_status(customer, started):
    response = client_for(customer).post(
        status_url(started.pk), {"status": "completed"}, format="json"
    )
    assert response.status_code == 403


def test_status_of_unknown_reservation_is_404(staff_member):
    response = client_for(staff_member).post(status_url(999), {"status": "completed"})
    assert response.status_code == 404


def test_lagos_constant_matches_settings(settings):
    assert str(LAGOS) == settings.TIME_ZONE
