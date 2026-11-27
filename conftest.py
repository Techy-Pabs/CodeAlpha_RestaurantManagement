import pytest
from django.core.cache import cache
from rest_framework.test import APIClient


@pytest.fixture(autouse=True)
def _clear_cache():
    """Throttle counters live in the cache; reset them around every test."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _plain_static_storage(settings):
    """Tests don't run collectstatic, so skip WhiteNoise's manifest lookup.

    With DEBUG off (as in CI) the manifest storage refuses any static file
    missing from the manifest, which would break every admin page test.
    """
    settings.STORAGES = {
        **settings.STORAGES,
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    }


@pytest.fixture
def api_client():
    return APIClient()


PASSWORD = "Tr1cky-Horse-Battery"


@pytest.fixture
def customer(django_user_model):
    return django_user_model.objects.create_user(
        username="ada", email="ada@example.com", password=PASSWORD, role="customer"
    )


@pytest.fixture
def staff_member(django_user_model):
    return django_user_model.objects.create_user(
        username="tunde", email="tunde@example.com", password=PASSWORD, role="staff"
    )


@pytest.fixture
def manager(django_user_model):
    return django_user_model.objects.create_user(
        username="ngozi", email="ngozi@example.com", password=PASSWORD, role="manager"
    )
