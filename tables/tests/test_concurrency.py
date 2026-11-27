"""Two customers book the last free table for the same slot at the same moment.

transaction=True gives real committed transactions on separate connections
(the usual test wrapper runs everything in one transaction, where two threads
can't race).

A plain race is not enough: one request usually finishes before the other
reads, and the loser then simply sees the table taken, which passes even
with no constraint at all. So both threads wait at a barrier right after
reading "the table is free" and before inserting. Both then try to insert,
and only the exclusion constraint can stop the second one.
"""

import threading

import pytest
from django.db import connection

from tables import booking
from tables.models import Reservation, ReservationStatus

from .conftest import TOMORROW, at, client_for, make_table, reserve
from .test_reservations_api import book

SEVEN_PM = at(TOMORROW, "19:00")


@pytest.mark.django_db(transaction=True)
def test_two_customers_racing_for_the_last_table(django_user_model, monkeypatch):
    make = django_user_model.objects.create_user
    early_bird = make(username="early", email="early@example.com", password="x")
    racers = [
        make(username="racer1", email="racer1@example.com", password="x"),
        make(username="racer2", email="racer2@example.com", password="x"),
    ]
    reserve(early_bird, make_table(1, 4), SEVEN_PM)  # one table taken...
    last = make_table(2, 4)  # ...one left

    both_have_read = threading.Barrier(len(racers))
    real_lookup = booking.free_tables_at

    def lookup_then_wait(starts, party_size):
        free = real_lookup(starts, party_size)
        both_have_read.wait(timeout=10)
        return free

    monkeypatch.setattr(booking, "free_tables_at", lookup_then_wait)

    results, errors = {}, []

    def attempt(user):
        try:
            results[user.username] = book(client_for(user))
        except Exception as exc:  # surface thread failures in the main thread
            errors.append(exc)
        finally:
            connection.close()  # each thread opened its own DB connection

    threads = [threading.Thread(target=attempt, args=(u,)) for u in racers]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not errors, errors
    codes = sorted(r.status_code for r in results.values())
    assert codes == [201, 409], codes
    loser = next(r for r in results.values() if r.status_code == 409)
    assert loser.data["detail"] == "No table available at that time"
    assert Reservation.objects.filter(table=last, status=ReservationStatus.BOOKED).count() == 1
