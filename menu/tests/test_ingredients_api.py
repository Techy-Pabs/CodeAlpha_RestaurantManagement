"""Ingredients, restocking and the stock ledger (managers only)."""

from decimal import Decimal

import pytest
from django.db import connection
from django.db.models import Sum
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from menu import stock
from menu.models import Ingredient, RecipeItem, StockMovement, StockReason

pytestmark = pytest.mark.django_db

INGREDIENTS = reverse("menu:ingredient-list")


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def boss(manager):
    return client_for(manager)


def detail(pk):
    return reverse("menu:ingredient-detail", args=[pk])


def restock_url(pk):
    return reverse("menu:ingredient-restock", args=[pk])


def movements_url(pk):
    return reverse("menu:ingredient-movements", args=[pk])


def ledger_total(ingredient):
    return ingredient.movements.aggregate(total=Sum("change"))["total"] or Decimal("0")


# --- CRUD ---------------------------------------------------------------------


def test_create_with_opening_stock_records_an_adjustment(boss, manager):
    response = boss.post(
        INGREDIENTS,
        {"name": "Palm oil", "unit": "ml", "stock_quantity": "2500", "low_stock_threshold": "500"},
        format="json",
    )
    assert response.status_code == 201
    assert response.data["stock_quantity"] == "2500.000"
    assert response.data["is_low_on_stock"] is False
    oil = Ingredient.objects.get(name="Palm oil")
    [movement] = oil.movements.all()
    assert movement.reason == StockReason.ADJUSTMENT
    assert movement.change == Decimal("2500")
    assert movement.created_by == manager
    assert movement.note == "Opening stock"


def test_create_without_stock_records_nothing(boss):
    response = boss.post(INGREDIENTS, {"name": "Salt", "unit": "g"}, format="json")
    assert response.status_code == 201
    assert response.data["stock_quantity"] == "0.000"
    assert not StockMovement.objects.exists()


@pytest.mark.parametrize(
    ("field", "value"),
    [("unit", "kg"), ("stock_quantity", "-1"), ("low_stock_threshold", "-0.5")],
)
def test_bad_ingredient_is_400(boss, field, value):
    body = {"name": "Salt", "unit": "g", field: value}
    response = boss.post(INGREDIENTS, body, format="json")
    assert response.status_code == 400
    assert field in response.data


def test_update_name_and_threshold(boss, ingredient):
    response = boss.patch(
        detail(ingredient.id),
        {"name": "Long-grain rice", "low_stock_threshold": "6000"},
        format="json",
    )
    assert response.status_code == 200
    assert response.data["name"] == "Long-grain rice"
    assert response.data["is_low_on_stock"] is True


def test_stock_cannot_be_edited_directly(boss, ingredient):
    response = boss.patch(detail(ingredient.id), {"stock_quantity": "99999"}, format="json")
    assert response.status_code == 400
    assert "restock" in str(response.data["stock_quantity"][0])
    ingredient.refresh_from_db()
    assert ingredient.stock_quantity == Decimal("5000")


def test_unit_cannot_be_changed(boss, ingredient):
    response = boss.patch(detail(ingredient.id), {"unit": "pcs"}, format="json")
    assert response.status_code == 400
    assert "unit" in response.data
    # Sending the same unit back (as a PUT would) is fine.
    put = boss.put(
        detail(ingredient.id),
        {"name": "Rice", "unit": "g", "low_stock_threshold": "1000"},
        format="json",
    )
    assert put.status_code == 200


def test_unused_ingredient_can_be_deleted(boss):
    salt = Ingredient.objects.create(name="Salt", unit="g")
    assert boss.delete(detail(salt.id)).status_code == 204


def test_ingredient_in_a_recipe_cannot_be_deleted(boss, ingredient, menu_item):
    RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=1)
    response = boss.delete(detail(ingredient.id))
    assert response.status_code == 409
    assert Ingredient.objects.filter(pk=ingredient.pk).exists()


def test_ingredient_with_history_cannot_be_deleted(boss, manager, ingredient):
    stock.restock(ingredient.id, Decimal("1"), by=manager)
    assert boss.delete(detail(ingredient.id)).status_code == 409


# --- ?low_stock= --------------------------------------------------------------


@pytest.fixture
def pantry():
    def make(name, stock_quantity, threshold):
        return Ingredient.objects.create(
            name=name, unit="g", stock_quantity=stock_quantity, low_stock_threshold=threshold
        )

    return {
        "low": make("Pepper", 100, 500),
        "at_threshold": make("Onion", 500, 500),  # "at or below" counts as low
        "fine": make("Rice", 5000, 1000),
    }


def names(response):
    return [row["name"] for row in response.data["results"]]


def test_low_stock_true(boss, pantry):
    assert names(boss.get(INGREDIENTS, {"low_stock": "true"})) == ["Onion", "Pepper"]


def test_low_stock_false(boss, pantry):
    assert names(boss.get(INGREDIENTS, {"low_stock": "false"})) == ["Rice"]


def test_no_filter_lists_all(boss, pantry):
    assert names(boss.get(INGREDIENTS)) == ["Onion", "Pepper", "Rice"]


def test_bad_low_stock_value_is_400(boss):
    response = boss.get(INGREDIENTS, {"low_stock": "maybe"})
    assert response.status_code == 400
    assert "low_stock" in response.data


# --- POST /api/ingredients/{id}/restock/ --------------------------------------


def test_restock_adds_stock_and_records_a_movement(boss, manager, ingredient):
    response = boss.post(
        restock_url(ingredient.id), {"quantity": "2500.5", "note": "Market run"}, format="json"
    )
    assert response.status_code == 200
    assert response.data["stock_quantity"] == "7500.500"
    ingredient.refresh_from_db()
    assert ingredient.stock_quantity == Decimal("7500.5")
    [movement] = ingredient.movements.all()
    assert movement.reason == StockReason.RESTOCK
    assert movement.change == Decimal("2500.5")
    assert movement.created_by == manager
    assert movement.note == "Market run"
    assert movement.order is None


@pytest.mark.parametrize("quantity", ["0", "-10", "0.0001", "lots", None])
def test_restock_quantity_must_be_above_zero(boss, ingredient, quantity):
    body = {} if quantity is None else {"quantity": quantity}
    response = boss.post(restock_url(ingredient.id), body, format="json")
    assert response.status_code == 400
    assert "quantity" in response.data
    assert not ingredient.movements.exists()


def test_restock_cannot_overflow_the_stock_column(boss, ingredient):
    response = boss.post(restock_url(ingredient.id), {"quantity": "999999999"}, format="json")
    assert response.status_code == 400
    assert "can't go above" in response.data["detail"]
    ingredient.refresh_from_db()
    assert ingredient.stock_quantity == Decimal("5000")
    assert not ingredient.movements.exists()


def test_restock_unknown_ingredient_is_404(boss):
    assert boss.post(restock_url(999), {"quantity": "1"}, format="json").status_code == 404


def test_restock_locks_the_ingredient_row(manager, ingredient):
    with CaptureQueriesContext(connection) as queries:
        stock.restock(ingredient.id, Decimal("1"), by=manager)
    assert any("FOR UPDATE" in q["sql"] for q in queries.captured_queries)


@pytest.mark.parametrize("who", ["customer", "staff_member"])
def test_only_managers_restock(request, who, ingredient):
    client = client_for(request.getfixturevalue(who))
    assert client.post(restock_url(ingredient.id), {"quantity": "1"}).status_code == 403


# --- GET /api/ingredients/{id}/movements/ -------------------------------------


def test_movements_newest_first_and_add_up_to_the_stock(boss, manager):
    created = boss.post(
        INGREDIENTS, {"name": "Beans", "unit": "g", "stock_quantity": "100"}, format="json"
    )
    beans = Ingredient.objects.get(pk=created.data["id"])
    boss.post(restock_url(beans.id), {"quantity": "50", "note": "first"}, format="json")
    boss.post(restock_url(beans.id), {"quantity": "25", "note": "second"}, format="json")

    response = boss.get(movements_url(beans.id))

    assert response.status_code == 200
    rows = response.data["results"]
    assert [r["note"] for r in rows] == ["second", "first", "Opening stock"]
    assert rows[0]["change"] == "25.000"
    assert rows[0]["reason"] == "restock"
    assert rows[0]["created_by"] == {"id": manager.id, "username": "ngozi"}
    assert rows[0]["order"] is None
    beans.refresh_from_db()
    assert ledger_total(beans) == beans.stock_quantity == Decimal("175")


def test_movements_of_one_ingredient_only(boss, manager, ingredient):
    other = Ingredient.objects.create(name="Oil", unit="ml")
    stock.restock(other.id, Decimal("5"), by=manager)
    assert boss.get(movements_url(ingredient.id)).data["results"] == []


def test_movements_query_count_is_fixed(boss, manager, ingredient, django_assert_num_queries):
    for _ in range(5):
        stock.restock(ingredient.id, Decimal("1"), by=manager)
    # ingredient lookup, count, page (created_by joined in)
    with django_assert_num_queries(3):
        boss.get(movements_url(ingredient.id))


def test_movements_unknown_ingredient_is_404(boss):
    assert boss.get(movements_url(999)).status_code == 404


def test_movement_keeps_history_when_its_author_is_deleted(django_user_model, ingredient):
    temp = django_user_model.objects.create_user(
        username="temp", email="temp@example.com", password="x", role="manager"
    )
    stock.restock(ingredient.id, Decimal("1"), by=temp)
    temp.delete()
    assert ingredient.movements.get().created_by is None
