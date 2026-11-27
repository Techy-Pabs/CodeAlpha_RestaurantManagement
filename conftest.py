from decimal import Decimal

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


@pytest.fixture
def table():
    from tables.models import Table

    return Table.objects.create(number=1, seats=4)


@pytest.fixture
def other_table():
    from tables.models import Table

    return Table.objects.create(number=2, seats=2)


@pytest.fixture
def category():
    from menu.models import MenuCategory

    return MenuCategory.objects.create(name="Mains", position=1)


@pytest.fixture
def menu_item(category):
    from menu.models import MenuItem

    return MenuItem.objects.create(
        category=category, name="Jollof Rice", description="Party jollof.", price=Decimal("3500.00")
    )


@pytest.fixture
def ingredient():
    from menu.models import Ingredient

    return Ingredient.objects.create(
        name="Rice", unit="g", stock_quantity=Decimal("5000"), low_stock_threshold=Decimal("1000")
    )
