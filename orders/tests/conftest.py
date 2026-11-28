from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from menu.models import Ingredient, MenuCategory, MenuItem, RecipeItem


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def waiter(staff_member):
    return client_for(staff_member)


def ingredient(name, stock, unit="g"):
    return Ingredient.objects.create(name=name, unit=unit, stock_quantity=Decimal(stock))


def dish(name, price, recipe=(), category=None, **extra):
    """A menu item with a recipe of (ingredient, quantity per portion)."""
    category = category or MenuCategory.objects.get_or_create(name="Mains")[0]
    item = MenuItem.objects.create(category=category, name=name, price=Decimal(price), **extra)
    for ing, quantity in recipe:
        RecipeItem.objects.create(menu_item=item, ingredient=ing, quantity=Decimal(quantity))
    return item


@pytest.fixture
def kitchen(table):
    """Rice 1000 g, chicken 4 pcs, oil 500 ml; jollof, chicken plate, water."""
    rice = ingredient("Rice", "1000")
    chicken = ingredient("Chicken", "4", unit="pcs")
    oil = ingredient("Oil", "500", unit="ml")
    return {
        "table": table,
        "rice": rice,
        "chicken": chicken,
        "oil": oil,
        # 300 g rice + 50 ml oil per plate
        "jollof": dish("Jollof Rice", "3500.00", [(rice, "300"), (oil, "50")]),
        # 1 piece of chicken + 100 g rice + 20 ml oil
        "chicken_plate": dish(
            "Chicken and Rice", "5000.00", [(chicken, "1"), (rice, "100"), (oil, "20")]
        ),
        "water": dish("Water", "300.00"),  # no recipe
    }


def stock_of(*ingredients):
    return [Ingredient.objects.get(pk=i.pk).stock_quantity for i in ingredients]
