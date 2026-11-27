"""Reservation settings come from the environment and are checked at start-up."""

from datetime import time

import pytest
from django.core.exceptions import ImproperlyConfigured

from config import settings as project_settings


def test_reservation_defaults():
    assert project_settings.OPENING_TIME == time(11, 0)
    assert project_settings.CLOSING_TIME == time(22, 0)
    assert project_settings.SLOT_MINUTES == 30
    assert project_settings.DEFAULT_DURATION_MINUTES == 90
    assert project_settings.MAX_DAYS_AHEAD == 30
    assert project_settings.MIN_LEAD_MINUTES == 60


def test_clock_setting_reads_the_environment(monkeypatch):
    monkeypatch.setenv("OPENING_TIME", " 09:30 ")
    assert project_settings._clock_setting("OPENING_TIME", "11:00") == time(9, 30)


@pytest.mark.parametrize("bad", ["9am", "25:00", "11"])
def test_bad_clock_setting_fails_loudly(monkeypatch, bad):
    monkeypatch.setenv("OPENING_TIME", bad)
    with pytest.raises(ImproperlyConfigured, match="OPENING_TIME must be a 24-hour time"):
        project_settings._clock_setting("OPENING_TIME", "11:00")


@pytest.mark.parametrize(("raw", "message"), [("thirty", "whole number"), ("2", "at least 5")])
def test_bad_number_setting_fails_loudly(monkeypatch, raw, message):
    monkeypatch.setenv("SLOT_MINUTES", raw)
    with pytest.raises(ImproperlyConfigured, match=message):
        project_settings._int_setting("SLOT_MINUTES", 30, minimum=5)
