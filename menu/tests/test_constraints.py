"""Every database rule on the menu and inventory models rejects bad data."""

from contextlib import contextmanager
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from menu.models import (
    Ingredient,
    MenuCategory,
    MenuItem,
    RecipeItem,
    StockMovement,
    StockReason,
)

pytestmark = pytest.mark.django_db


@contextmanager
def rejected(constraint_name):
    """The statement inside must fail with this named database constraint."""
    with pytest.raises(IntegrityError, match=constraint_name), transaction.atomic():
        yield


# --- MenuCategory -------------------------------------------------------------


def test_db_rejects_duplicate_category_name(category):
    with rejected("menu_menucategory_name_key"):
        MenuCategory.objects.create(name="Mains")


def test_categories_are_ordered_by_position():
    MenuCategory.objects.create(name="Drinks", position=3)
    MenuCategory.objects.create(name="Starters", position=0)
    MenuCategory.objects.create(name="Mains", position=1)
    assert [c.name for c in MenuCategory.objects.all()] == ["Starters", "Mains", "Drinks"]


def test_category_with_items_cannot_be_deleted(category, menu_item):
    with pytest.raises(ProtectedError):
        category.delete()


# --- MenuItem -----------------------------------------------------------------


def test_menu_item_defaults(menu_item):
    assert menu_item.is_active is True
    assert menu_item.price == Decimal("3500.00")


def test_db_rejects_duplicate_menu_item_name(category, menu_item):
    with rejected("menu_menuitem_name_key"):
        MenuItem.objects.create(category=category, name="Jollof Rice", price=Decimal("1"))


@pytest.mark.parametrize("price", [Decimal("0"), Decimal("-100")])
def test_db_rejects_price_not_above_zero(category, price):
    with rejected("menuitem_price_positive"):
        MenuItem.objects.create(category=category, name="Free Lunch", price=price)


def test_smallest_price_is_one_kobo(category):
    assert MenuItem.objects.create(category=category, name="Mint", price=Decimal("0.01")).pk


def test_model_validation_rejects_zero_price(category):
    item = MenuItem(category=category, name="Free Lunch", price=Decimal("0"))
    with pytest.raises(ValidationError) as exc_info:
        item.full_clean()
    assert "price" in exc_info.value.message_dict


# --- Ingredient ---------------------------------------------------------------


def test_db_rejects_duplicate_ingredient_name(ingredient):
    with rejected("menu_ingredient_name_key"):
        Ingredient.objects.create(name="Rice", unit="g")


def test_db_rejects_negative_stock():
    with rejected("ingredient_stock_not_negative"):
        Ingredient.objects.create(name="Pepper", unit="g", stock_quantity=Decimal("-0.001"))


def test_db_rejects_negative_low_stock_threshold():
    with rejected("ingredient_threshold_not_negative"):
        Ingredient.objects.create(name="Pepper", unit="g", low_stock_threshold=Decimal("-1"))


def test_db_rejects_unknown_unit():
    with rejected("ingredient_unit_valid"):
        Ingredient.objects.create(name="Pepper", unit="kg")


def test_zero_stock_and_threshold_are_allowed():
    pepper = Ingredient.objects.create(name="Pepper", unit="pcs")
    assert pepper.stock_quantity == 0 and pepper.low_stock_threshold == 0


@pytest.mark.parametrize(("stock", "low"), [("999", True), ("1000", True), ("1000.001", False)])
def test_is_low_on_stock_at_or_below_threshold(ingredient, stock, low):
    ingredient.stock_quantity = Decimal(stock)
    assert ingredient.is_low_on_stock is low


# --- RecipeItem ---------------------------------------------------------------


def test_db_rejects_same_ingredient_twice_in_a_recipe(menu_item, ingredient):
    RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=Decimal("200"))
    with rejected("recipeitem_unique_ingredient_per_item"):
        RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=Decimal("5"))


@pytest.mark.parametrize("quantity", [Decimal("0"), Decimal("-1")])
def test_db_rejects_quantity_not_above_zero(menu_item, ingredient, quantity):
    with rejected("recipeitem_quantity_positive"):
        RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=quantity)


def test_same_ingredient_in_two_recipes_is_allowed(category, menu_item, ingredient):
    fried_rice = MenuItem.objects.create(category=category, name="Fried Rice", price=Decimal("1"))
    RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=Decimal("200"))
    RecipeItem.objects.create(menu_item=fried_rice, ingredient=ingredient, quantity=Decimal("180"))
    assert ingredient.recipe_items.count() == 2


def test_ingredient_used_in_a_recipe_cannot_be_deleted(menu_item, ingredient):
    RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=Decimal("200"))
    with pytest.raises(ProtectedError):
        ingredient.delete()


def test_deleting_a_menu_item_deletes_its_recipe(menu_item, ingredient):
    RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=Decimal("200"))
    menu_item.delete()
    assert not RecipeItem.objects.exists()
    assert Ingredient.objects.filter(pk=ingredient.pk).exists()


# --- MenuCategory.is_active ---------------------------------------------------


def test_category_is_active_by_default(category):
    assert category.is_active is True


# --- StockMovement ------------------------------------------------------------


@pytest.fixture
def an_order(table):
    from orders.models import Order

    return Order.objects.create(table=table)


def move(ingredient, change, reason, order=None, **extra):
    return StockMovement.objects.create(
        ingredient=ingredient, change=Decimal(change), reason=reason, order=order, **extra
    )


@pytest.mark.parametrize(
    ("change", "reason", "with_order"),
    [
        ("-200", StockReason.ORDER, True),
        ("200", StockReason.ORDER_CANCELLED, True),
        ("1000", StockReason.RESTOCK, False),
        ("-5", StockReason.ADJUSTMENT, False),
        ("5", StockReason.ADJUSTMENT, False),
    ],
)
def test_valid_movements_are_accepted(ingredient, an_order, change, reason, with_order):
    assert move(ingredient, change, reason, an_order if with_order else None).pk


def test_db_rejects_zero_change(ingredient):
    with rejected("stockmovement_change_not_zero"):
        move(ingredient, "0", StockReason.ADJUSTMENT)


def test_db_rejects_unknown_reason(ingredient):
    with rejected("stockmovement_reason_valid"):
        move(ingredient, "1", "theft")


@pytest.mark.parametrize("reason", [StockReason.ORDER, StockReason.ORDER_CANCELLED])
def test_db_rejects_order_movement_without_an_order(ingredient, reason):
    with rejected("stockmovement_order_matches_reason"):
        move(ingredient, "-1" if reason == StockReason.ORDER else "1", reason)


@pytest.mark.parametrize("reason", [StockReason.RESTOCK, StockReason.ADJUSTMENT])
def test_db_rejects_restock_or_adjustment_linked_to_an_order(ingredient, an_order, reason):
    with rejected("stockmovement_order_matches_reason"):
        move(ingredient, "1", reason, an_order)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("5", StockReason.ORDER),
        ("-5", StockReason.ORDER_CANCELLED),
        ("-5", StockReason.RESTOCK),
    ],
)
def test_db_rejects_wrong_sign_for_reason(ingredient, an_order, change, reason):
    order = an_order if reason != StockReason.RESTOCK else None
    with rejected("stockmovement_sign_matches_reason"):
        move(ingredient, change, reason, order)


def test_ingredient_with_movements_cannot_be_deleted(ingredient):
    move(ingredient, "1", StockReason.RESTOCK)
    with pytest.raises(ProtectedError):
        ingredient.delete()


def test_order_with_movements_cannot_be_deleted(ingredient, an_order):
    move(ingredient, "-1", StockReason.ORDER, an_order)
    with pytest.raises(ProtectedError):
        an_order.delete()


def test_movements_are_newest_first(ingredient):
    first = move(ingredient, "1", StockReason.RESTOCK)
    second = move(ingredient, "2", StockReason.RESTOCK)
    assert list(StockMovement.objects.all()) == [second, first]


def test_movement_str(ingredient):
    movement = StockMovement.objects.get(pk=move(ingredient, "250", StockReason.RESTOCK).pk)
    assert str(movement) == "+250.000 g Rice (restock)"
