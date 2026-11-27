from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest
from rest_framework.test import APIClient

from tables.models import Reservation, Table

LAGOS = ZoneInfo("Africa/Lagos")
# Tests run at a fixed "now": Tuesday 1 December 2026, 14:10 in Lagos.
NOW = datetime(2026, 12, 1, 14, 10, tzinfo=LAGOS)
TODAY = NOW.date()
TOMORROW = TODAY + timedelta(days=1)


def at(day, hhmm):
    """Aware Lagos datetime for a date and "HH:MM"."""
    return datetime.combine(day, time.fromisoformat(hhmm), tzinfo=LAGOS)


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


def freeze(monkeypatch, moment):
    """Make timezone.now() return `moment` (also inside other threads)."""
    monkeypatch.setattr("django.utils.timezone.now", lambda: moment)


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch):
    freeze(monkeypatch, NOW)
    return NOW


def make_table(number, seats, **extra):
    return Table.objects.create(number=number, seats=seats, **extra)


def reserve(customer, table, starts_at, minutes=90, **extra):
    """A reservation written straight to the database (no API rules)."""
    return Reservation.objects.create(
        customer=customer,
        table=table,
        party_size=extra.pop("party_size", 2),
        starts_at=starts_at,
        ends_at=starts_at + timedelta(minutes=minutes),
        **extra,
    )


def iso(day: date):
    return day.isoformat()
