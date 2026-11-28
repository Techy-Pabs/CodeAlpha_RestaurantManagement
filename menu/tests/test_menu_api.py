"""GET /api/menu/ (public) and the manager endpoints for categories, dishes and recipes."""

from decimal import Decimal

import pytest
from django.urls import reverse
from rest_framework.test import APIClient

from menu.models import Ingredient, MenuCategory, MenuItem, RecipeItem

pytestmark = pytest.mark.django_db

MENU = reverse("menu:menu")
CATEGORIES = reverse("menu:category-list")
ITEMS = reverse("menu:item-list")
RECIPE_ITEMS = reverse("menu:recipe-item-list")


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def boss(manager):
    return client_for(manager)


def dish(category, name, price="1000.00", **extra):
    return MenuItem.objects.create(category=category, name=name, price=Decimal(price), **extra)


def stocked(name, stock, unit="g"):
    return Ingredient.objects.create(name=name, unit=unit, stock_quantity=Decimal(stock))


# --- GET /api/menu/ -----------------------------------------------------------


def test_menu_is_public_in_position_order_with_active_dishes_only(api_client):
    drinks = MenuCategory.objects.create(name="Drinks", position=3)
    starters = MenuCategory.objects.create(name="Starters", position=1)
    MenuCategory.objects.create(name="Old specials", position=0, is_active=False)
    dish(drinks, "Zobo", "800.00")
    dish(drinks, "Chapman", "1500.00")
    dish(drinks, "Retired drink", is_active=False)
    dish(starters, "Puff-puff", "700.00")

    response = api_client.get(MENU)

    assert response.status_code == 200
    assert [c["name"] for c in response.data] == ["Starters", "Drinks"]
    assert [i["name"] for i in response.data[1]["items"]] == ["Chapman", "Zobo"]
    assert response.data[1]["items"][0] == {
        "id": MenuItem.objects.get(name="Chapman").id,
        "name": "Chapman",
        "description": "",
        "price": "1500.00",
        "is_available": True,
    }


def test_menu_ignores_a_stale_token(api_client):
    api_client.credentials(HTTP_AUTHORIZATION="Bearer junk")
    assert api_client.get(MENU).status_code == 200


def test_dish_with_enough_stock_for_one_portion_is_available(api_client, category):
    jollof = dish(category, "Jollof Rice")
    RecipeItem.objects.create(menu_item=jollof, ingredient=stocked("Rice", "200"), quantity=200)
    RecipeItem.objects.create(menu_item=jollof, ingredient=stocked("Oil", "30"), quantity=30)
    assert api_client.get(MENU).data[0]["items"][0]["is_available"] is True


def test_dish_short_of_any_one_ingredient_is_unavailable(api_client, category):
    jollof = dish(category, "Jollof Rice")
    RecipeItem.objects.create(menu_item=jollof, ingredient=stocked("Rice", "5000"), quantity=200)
    RecipeItem.objects.create(menu_item=jollof, ingredient=stocked("Oil", "29.999"), quantity=30)
    assert api_client.get(MENU).data[0]["items"][0]["is_available"] is False


def test_dish_without_a_recipe_is_available(api_client, category):
    dish(category, "Bottled water")
    assert api_client.get(MENU).data[0]["items"][0]["is_available"] is True


def test_menu_runs_a_fixed_number_of_queries(api_client, django_assert_num_queries):
    def build(n):
        rice = stocked(f"Rice {n}", "100")
        for c in range(n):
            cat = MenuCategory.objects.create(name=f"Cat {n}-{c}", position=c)
            for d in range(n):
                item = dish(cat, f"Dish {n}-{c}-{d}")
                RecipeItem.objects.create(menu_item=item, ingredient=rice, quantity=50)

    build(1)
    with django_assert_num_queries(2):  # categories, then their dishes
        api_client.get(MENU)
    build(4)
    with django_assert_num_queries(2):
        assert len(api_client.get(MENU).data) == 5


# --- who may manage the menu --------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        CATEGORIES,
        ITEMS,
        RECIPE_ITEMS,
        reverse("menu:ingredient-list"),
    ],
)
@pytest.mark.parametrize("who", ["customer", "staff_member"])
def test_only_managers_manage_the_menu(request, url, who):
    client = client_for(request.getfixturevalue(who))
    assert client.get(url).status_code == 403
    assert client.post(url, {}, format="json").status_code == 403


def test_anonymous_gets_401(api_client):
    assert api_client.get(CATEGORIES).status_code == 401


# --- categories ---------------------------------------------------------------


def test_manager_creates_updates_and_deactivates_a_category(boss):
    created = boss.post(CATEGORIES, {"name": "Soups", "position": 2}, format="json")
    assert created.status_code == 201
    assert created.data == {
        "id": created.data["id"],
        "name": "Soups",
        "position": 2,
        "is_active": True,
    }
    url = reverse("menu:category-detail", args=[created.data["id"]])

    assert boss.patch(url, {"position": 5}, format="json").data["position"] == 5

    gone = boss.post(reverse("menu:category-deactivate", args=[created.data["id"]]))
    assert gone.status_code == 200
    assert gone.data["is_active"] is False
    assert boss.get(MENU).data == []
    # Undo with PATCH; the manager list still shows inactive ones.
    assert boss.patch(url, {"is_active": True}, format="json").data["is_active"] is True
    assert len(boss.get(CATEGORIES).data["results"]) == 1


def test_duplicate_category_name_is_400(boss, category):
    response = boss.post(CATEGORIES, {"name": "Mains"}, format="json")
    assert response.status_code == 400
    assert "name" in response.data


def test_categories_cannot_be_deleted(boss, category):
    url = reverse("menu:category-detail", args=[category.id])
    assert boss.delete(url).status_code == 405


def test_deactivating_a_category_hides_its_dishes(boss, category, menu_item):
    boss.post(reverse("menu:category-deactivate", args=[category.id]))
    assert boss.get(MENU).data == []


def test_deactivate_unknown_category_is_404(boss):
    assert boss.post(reverse("menu:category-deactivate", args=[999])).status_code == 404


# --- dishes -------------------------------------------------------------------


def test_manager_adds_a_dish(boss, category):
    response = boss.post(
        ITEMS,
        {"category": category.id, "name": "Egusi Soup", "price": "4200.50", "description": "Rich."},
        format="json",
    )
    assert response.status_code == 201
    assert response.data["price"] == "4200.50"
    assert response.data["is_active"] is True
    assert response.data["is_available"] is True
    assert response.data["recipe"] == []


@pytest.mark.parametrize("price", ["0", "-5", "0.001", "12345678901", "free"])
def test_bad_price_is_400(boss, category, price):
    response = boss.post(
        ITEMS, {"category": category.id, "name": "X", "price": price}, format="json"
    )
    assert response.status_code == 400
    assert "price" in response.data


def test_dish_in_unknown_category_is_400(boss):
    response = boss.post(ITEMS, {"category": 999, "name": "X", "price": "10"}, format="json")
    assert response.status_code == 400
    assert "category" in response.data


def test_manager_updates_and_deactivates_a_dish(boss, menu_item):
    url = reverse("menu:item-detail", args=[menu_item.id])
    assert boss.patch(url, {"price": "3900.00"}, format="json").data["price"] == "3900.00"
    response = boss.post(reverse("menu:item-deactivate", args=[menu_item.id]))
    assert response.status_code == 200
    assert response.data["is_active"] is False
    assert boss.get(MENU).data[0]["items"] == []


def test_dish_detail_shows_its_recipe_and_availability(boss, menu_item, ingredient):
    RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=6000)
    response = boss.get(reverse("menu:item-detail", args=[menu_item.id]))
    assert response.data["is_available"] is False  # 5000 g of rice, needs 6000
    [line] = response.data["recipe"]
    assert line["ingredient"] == ingredient.id
    assert line["ingredient_name"] == "Rice"
    assert line["unit"] == "g"
    assert line["quantity"] == "6000.000"


def test_dishes_cannot_be_deleted(boss, menu_item):
    assert boss.delete(reverse("menu:item-detail", args=[menu_item.id])).status_code == 405


# --- recipe lines -------------------------------------------------------------


def test_manager_builds_a_recipe(boss, menu_item, ingredient):
    created = boss.post(
        RECIPE_ITEMS,
        {"menu_item": menu_item.id, "ingredient": ingredient.id, "quantity": "250"},
        format="json",
    )
    assert created.status_code == 201
    assert created.data["quantity"] == "250.000"
    url = reverse("menu:recipe-item-detail", args=[created.data["id"]])

    assert boss.patch(url, {"quantity": "300.5"}, format="json").data["quantity"] == "300.500"
    assert boss.delete(url).status_code == 204
    assert not RecipeItem.objects.exists()


def test_same_ingredient_twice_in_a_recipe_is_400(boss, menu_item, ingredient):
    body = {"menu_item": menu_item.id, "ingredient": ingredient.id, "quantity": "1"}
    assert boss.post(RECIPE_ITEMS, body, format="json").status_code == 201
    response = boss.post(RECIPE_ITEMS, body, format="json")
    assert response.status_code == 400


@pytest.mark.parametrize("quantity", ["0", "-1", "0.0001"])
def test_recipe_quantity_must_be_positive(boss, menu_item, ingredient, quantity):
    body = {"menu_item": menu_item.id, "ingredient": ingredient.id, "quantity": quantity}
    response = boss.post(RECIPE_ITEMS, body, format="json")
    assert response.status_code == 400
    assert "quantity" in response.data


def test_recipe_line_cannot_switch_ingredient(boss, menu_item, ingredient):
    line = RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=1)
    oil = stocked("Oil", "10", unit="ml")
    response = boss.patch(
        reverse("menu:recipe-item-detail", args=[line.id]), {"ingredient": oil.id}, format="json"
    )
    assert response.status_code == 400
    assert "ingredient" in response.data


def test_recipe_lines_filter_by_dish(boss, category, ingredient):
    a, b = dish(category, "A"), dish(category, "B")
    line = RecipeItem.objects.create(menu_item=a, ingredient=ingredient, quantity=1)
    RecipeItem.objects.create(menu_item=b, ingredient=ingredient, quantity=1)
    response = boss.get(RECIPE_ITEMS, {"menu_item": a.id})
    assert [r["id"] for r in response.data["results"]] == [line.id]
    assert boss.get(RECIPE_ITEMS, {"menu_item": "abc"}).status_code == 400
