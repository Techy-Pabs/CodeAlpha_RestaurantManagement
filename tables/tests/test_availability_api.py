"""GET /api/tables/availability/: public, validated, and a fixed number of queries."""

from datetime import timedelta

import pytest
from django.urls import reverse

from tables.models import ReservationStatus, Table

from .conftest import NOW, TODAY, TOMORROW, at, freeze, iso, make_table, reserve

pytestmark = pytest.mark.django_db

URL = reverse("tables:availability")

# 11:00 ... 20:30: every 30 minutes, the last start that still ends by 22:00.
ALL_SLOTS = [f"{h:02d}:{m:02d}" for h in range(11, 21) for m in (0, 30)]


def get(api_client, **params):
    return api_client.get(URL, params)


def table_numbers(response):
    [slot] = response.data["slots"]
    return [t["number"] for t in slot["tables"]]


def slot_times(response):
    return [s["time"] for s in response.data["slots"]]


# --- input validation ---------------------------------------------------------


def test_date_and_party_size_are_required(api_client):
    response = get(api_client)
    assert response.status_code == 400
    assert set(response.data) == {"date", "party_size"}


@pytest.mark.parametrize("bad", ["tomorrow", "2026-13-01", "01/12/2026", ""])
def test_bad_date_is_400(api_client, bad):
    response = get(api_client, date=bad, party_size=2)
    assert response.status_code == 400
    assert "date" in response.data


@pytest.mark.parametrize("bad", ["0", "-1", "21", "two", "2.5"])
def test_bad_party_size_is_400(api_client, bad):
    response = get(api_client, date=iso(TOMORROW), party_size=bad)
    assert response.status_code == 400
    assert "party_size" in response.data


def test_party_bigger_than_any_table_gets_a_friendly_message(api_client):
    response = get(api_client, date=iso(TOMORROW), party_size=21)
    assert "largest table seats 20" in str(response.data["party_size"][0])


@pytest.mark.parametrize("bad", ["7pm", "19", "19:00:00", "25:00"])
def test_bad_time_format_is_400(api_client, bad):
    response = get(api_client, date=iso(TOMORROW), party_size=2, time=bad)
    assert response.status_code == 400
    assert "time" in response.data


def test_past_date_is_400(api_client):
    response = get(api_client, date=iso(TODAY - timedelta(days=1)), party_size=2)
    assert response.status_code == 400
    assert response.data["date"] == ["That date has already passed."]


def test_date_beyond_max_days_ahead_is_400(api_client):
    response = get(api_client, date=iso(TODAY + timedelta(days=31)), party_size=2)
    assert response.status_code == 400
    assert response.data["date"] == ["You can book at most 30 days ahead."]


@pytest.mark.parametrize(
    ("day", "hhmm", "message"),
    [
        (TODAY, "13:00", "That time has already passed."),
        (TODAY, "15:00", "Book at least 60 minutes ahead."),  # 50 minutes from now
        (TOMORROW, "10:30", "Reservations start between 11:00 and 20:30"),
        (TOMORROW, "21:00", "Reservations start between 11:00 and 20:30"),  # ends 22:30
        (TOMORROW, "19:15", "Reservations start every 30 minutes from 11:00"),
    ],
)
def test_unbookable_time_is_400(api_client, day, hhmm, message):
    response = get(api_client, date=iso(day), party_size=2, time=hhmm)
    assert response.status_code == 400
    assert str(response.data["time"][0]).startswith(message)


# --- with ?time= --------------------------------------------------------------


def test_with_time_lists_fitting_free_tables_smallest_first(api_client, customer):
    make_table(1, 6)
    make_table(2, 2)  # too small for 3
    make_table(3, 4)
    make_table(4, 4, is_active=False)  # never offered
    make_table(5, 8)
    booked = make_table(6, 4)
    reserve(customer, booked, at(TOMORROW, "18:30"))  # 18:30-20:00 overlaps 19:00

    response = get(api_client, date=iso(TOMORROW), party_size=3, time="19:00")

    assert response.status_code == 200
    assert table_numbers(response) == [3, 1, 5]  # 4, 6 then 8 seats
    [slot] = response.data["slots"]
    assert slot["time"] == "19:00"
    assert slot["starts_at"] == "2026-12-02T19:00:00+01:00"
    assert slot["ends_at"] == "2026-12-02T20:30:00+01:00"
    assert response.data["duration_minutes"] == 90


def test_back_to_back_booking_does_not_block(api_client, customer):
    table = make_table(1, 4)
    reserve(customer, table, at(TOMORROW, "17:30"))  # ends 19:00 exactly
    reserve(customer, table, at(TOMORROW, "20:30"))  # starts when 19:00 ends
    response = get(api_client, date=iso(TOMORROW), party_size=2, time="19:00")
    assert table_numbers(response) == [1]


@pytest.mark.parametrize(
    "status", [ReservationStatus.CANCELLED, ReservationStatus.COMPLETED, ReservationStatus.NO_SHOW]
)
def test_only_booked_reservations_hold_a_table(api_client, customer, status):
    table = make_table(1, 4)
    reserve(customer, table, at(TOMORROW, "19:00"), status=status)
    response = get(api_client, date=iso(TOMORROW), party_size=2, time="19:00")
    assert table_numbers(response) == [1]


def test_with_time_and_nothing_free_returns_an_empty_slot(api_client, customer):
    table = make_table(1, 4)
    reserve(customer, table, at(TOMORROW, "19:00"))
    response = get(api_client, date=iso(TOMORROW), party_size=2, time="19:00")
    assert response.status_code == 200
    assert table_numbers(response) == []


def test_last_slot_is_bookable(api_client):
    make_table(1, 4)
    response = get(api_client, date=iso(TOMORROW), party_size=2, time="20:30")
    assert table_numbers(response) == [1]


def test_exactly_min_lead_ahead_is_allowed(api_client, monkeypatch):
    freeze(monkeypatch, at(TODAY, "14:30"))
    make_table(1, 4)
    response = get(api_client, date=iso(TODAY), party_size=2, time="15:30")
    assert table_numbers(response) == [1]


# --- without ?time= -----------------------------------------------------------


def test_without_time_lists_every_slot_tomorrow(api_client):
    make_table(1, 4)
    response = get(api_client, date=iso(TOMORROW), party_size=2)
    assert response.status_code == 200
    assert slot_times(response) == ALL_SLOTS
    assert len(ALL_SLOTS) == 20


def test_without_time_today_skips_past_and_too_soon_slots(api_client):
    make_table(1, 4)
    response = get(api_client, date=iso(TODAY), party_size=2)
    # Now is 14:10: 14:30 and 15:00 are under 60 minutes away.
    assert slot_times(response) == [t for t in ALL_SLOTS if t >= "15:30"]


def test_without_time_hides_slots_with_no_free_table(api_client, customer):
    small, large = make_table(1, 2), make_table(2, 6)
    reserve(customer, large, at(TOMORROW, "19:00"))  # 19:00-20:30
    response = get(api_client, date=iso(TOMORROW), party_size=4)
    # 18:00 (to 19:30) through 20:00 overlap; the 2-seat table doesn't fit 4.
    hidden = {"18:00", "18:30", "19:00", "19:30", "20:00"}
    assert slot_times(response) == [t for t in ALL_SLOTS if t not in hidden]
    first = response.data["slots"][0]
    assert [t["id"] for t in first["tables"]] == [large.id]
    assert small.id not in [t["id"] for s in response.data["slots"] for t in s["tables"]]


def test_without_time_on_the_last_bookable_day_stops_at_max_days(api_client):
    make_table(1, 4)
    last_day = (NOW + timedelta(days=30)).date()
    response = get(api_client, date=iso(last_day), party_size=2)
    # Exactly 30 days from now is 14:10, so 14:00 is the last start allowed.
    assert slot_times(response) == [t for t in ALL_SLOTS if t <= "14:00"]


def test_no_tables_at_all_means_no_slots(api_client):
    response = get(api_client, date=iso(TOMORROW), party_size=2)
    assert response.status_code == 200
    assert response.data["slots"] == []


def test_respects_custom_opening_hours(api_client, settings):
    settings.OPENING_TIME = settings.OPENING_TIME.replace(hour=17)
    settings.CLOSING_TIME = settings.CLOSING_TIME.replace(hour=20)
    settings.SLOT_MINUTES = 60
    settings.DEFAULT_DURATION_MINUTES = 120
    make_table(1, 4)
    response = get(api_client, date=iso(TOMORROW), party_size=2)
    assert slot_times(response) == ["17:00", "18:00"]
    assert response.data["duration_minutes"] == 120


# --- access and query count ---------------------------------------------------


def test_is_public_and_ignores_a_stale_token(api_client):
    api_client.credentials(HTTP_AUTHORIZATION="Bearer not-a-real-token")
    assert get(api_client, date=iso(TOMORROW), party_size=2).status_code == 200


def _crowded(customer, tables, bookings):
    for n in range(1, tables + 1):
        make_table(n, 2 + n % 4)
    for i, table in enumerate(Table.objects.all()[:bookings]):
        reserve(customer, table, at(TOMORROW, "12:00") + timedelta(hours=i))


@pytest.mark.parametrize(("tables", "bookings"), [(1, 0), (8, 6)])
@pytest.mark.parametrize("with_time", [True, False])
def test_fixed_number_of_queries(
    api_client, customer, django_assert_num_queries, tables, bookings, with_time
):
    _crowded(customer, tables, bookings)
    params = {"date": iso(TOMORROW), "party_size": 2}
    if with_time:
        params["time"] = "19:00"
    with django_assert_num_queries(2):  # fitting tables, then bookings in the window
        assert get(api_client, **params).status_code == 200
