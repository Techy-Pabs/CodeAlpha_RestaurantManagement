"""Manager reports: sales per day, best-selling dishes and stock alerts."""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.urls import reverse
from rest_framework.test import APIClient

from menu.models import Ingredient, MenuCategory, MenuItem, RecipeItem
from orders.models import Order, OrderItem, OrderStatus
from tables.models import Table

pytestmark = pytest.mark.django_db

LAGOS = ZoneInfo("Africa/Lagos")
UTC = ZoneInfo("UTC")
# Reports run at a fixed "now": Wednesday 9 December 2026, 15:00 in Lagos.
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=LAGOS)
TODAY = NOW.date()

SALES = reverse("reports:sales")
TOP_ITEMS = reverse("reports:top-items")
STOCK_ALERTS = reverse("reports:stock-alerts")
REPORTS = [SALES, TOP_ITEMS, STOCK_ALERTS]
D = Decimal


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


def client_for(user):
    client = APIClient()
    client.force_authenticate(user)
    return client


@pytest.fixture
def boss(manager):
    return client_for(manager)


@pytest.fixture
def dishes():
    mains = MenuCategory.objects.create(name="Mains", position=1)
    drinks = MenuCategory.objects.create(name="Drinks", position=2)
    return {
        "jollof": MenuItem.objects.create(category=mains, name="Jollof Rice", price=D("3500")),
        "suya": MenuItem.objects.create(category=mains, name="Suya", price=D("2500")),
        "zobo": MenuItem.objects.create(category=drinks, name="Zobo", price=D("800")),
    }


def paid_order(paid_at, *lines, status=OrderStatus.PAID):
    """An order with [(dish, quantity, unit price)], paid at `paid_at`."""
    table = Table.objects.get_or_create(number=1, defaults={"seats": 4})[0]
    order = Order.objects.create(table=table, status=status)
    Order.objects.filter(pk=order.pk).update(
        paid_at=paid_at if status == OrderStatus.PAID else None
    )
    for dish, quantity, price in lines:
        OrderItem.objects.create(
            order=order, menu_item=dish, quantity=quantity, unit_price=D(price)
        )
    return order


def lagos(day, hhmm):
    hour, minute = map(int, hhmm.split(":"))
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=LAGOS)


def get(client, url, **params):
    return client.get(url, params)


# --- who may see reports ------------------------------------------------------


@pytest.mark.parametrize("url", REPORTS)
def test_anonymous_gets_401(api_client, url):
    assert api_client.get(url).status_code == 401


@pytest.mark.parametrize("url", REPORTS)
@pytest.mark.parametrize("who", ["customer", "staff_member"])
def test_only_managers_see_reports(request, url, who):
    response = client_for(request.getfixturevalue(who)).get(url)
    assert response.status_code == 403
    assert response.data["detail"] == "Only managers can do this."


@pytest.mark.parametrize("url", REPORTS)
def test_managers_see_reports(boss, url):
    assert boss.get(url).status_code == 200


# --- sales --------------------------------------------------------------------


def test_sales_defaults_to_today(boss, dishes):
    paid_order(lagos(TODAY, "13:00"), (dishes["jollof"], 2, "3500"), (dishes["zobo"], 1, "800"))
    paid_order(lagos(TODAY, "14:00"), (dishes["suya"], 1, "2500"))
    paid_order(lagos(date(2026, 12, 8), "20:00"), (dishes["suya"], 5, "2500"))  # yesterday

    data = boss.get(SALES).data

    assert data["from"] == data["to"] == "2026-12-09"
    assert data["days"] == [
        {
            "date": "2026-12-09",
            "paid_orders": 2,
            "revenue": "10300.00",
            "average_order_value": "5150.00",
        }
    ]
    assert data["totals"] == {
        "paid_orders": 2,
        "revenue": "10300.00",
        "average_order_value": "5150.00",
    }


def test_sales_lists_every_day_with_totals(boss, dishes):
    paid_order(lagos(date(2026, 12, 1), "12:00"), (dishes["jollof"], 1, "3500"))
    paid_order(lagos(date(2026, 12, 1), "19:00"), (dishes["jollof"], 1, "3000"))
    paid_order(lagos(date(2026, 12, 3), "12:00"), (dishes["suya"], 1, "2500"))

    data = get(boss, SALES, **{"from": "2026-12-01", "to": "2026-12-03"}).data

    assert [(d["date"], d["paid_orders"], d["revenue"]) for d in data["days"]] == [
        ("2026-12-01", 2, "6500.00"),
        ("2026-12-02", 0, "0.00"),
        ("2026-12-03", 1, "2500.00"),
    ]
    assert data["days"][0]["average_order_value"] == "3250.00"
    assert data["days"][1]["average_order_value"] == "0.00"
    assert data["totals"] == {
        "paid_orders": 3,
        "revenue": "9000.00",
        "average_order_value": "3000.00",
    }


def test_sales_rounds_the_average_to_kobo(boss, dishes):
    for price in ("1000.00", "1000.00", "1000.01"):
        paid_order(lagos(TODAY, "12:00"), (dishes["zobo"], 1, price))
    totals = boss.get(SALES).data["totals"]
    assert totals["revenue"] == "3000.01"
    assert totals["average_order_value"] == "1000.00"


@pytest.mark.parametrize(
    "status", [OrderStatus.PLACED, OrderStatus.PREPARING, OrderStatus.SERVED, OrderStatus.CANCELLED]
)
def test_sales_count_only_paid_orders(boss, dishes, status):
    paid_order(lagos(TODAY, "12:00"), (dishes["jollof"], 1, "3500"), status=status)
    assert boss.get(SALES).data["totals"]["paid_orders"] == 0


def test_sales_use_the_price_ordered_at_not_todays_price(boss, dishes):
    paid_order(lagos(TODAY, "12:00"), (dishes["jollof"], 2, "3000"))
    MenuItem.objects.filter(pk=dishes["jollof"].pk).update(price=D("9999"))
    assert boss.get(SALES).data["totals"]["revenue"] == "6000.00"


# --- the Lagos day boundary ---------------------------------------------------


def test_order_paid_at_half_past_midnight_lagos_counts_for_the_lagos_day(boss, dishes):
    paid_at = lagos(date(2026, 12, 5), "00:30")
    # Still 4 December in UTC: a UTC day boundary would put it on the wrong day.
    assert paid_at.astimezone(UTC).date() == date(2026, 12, 4)
    paid_order(paid_at, (dishes["suya"], 3, "2500"))

    data = get(boss, SALES, **{"from": "2026-12-04", "to": "2026-12-05"}).data

    assert [(d["date"], d["paid_orders"], d["revenue"]) for d in data["days"]] == [
        ("2026-12-04", 0, "0.00"),
        ("2026-12-05", 1, "7500.00"),
    ]
    only_the_4th = get(boss, SALES, **{"from": "2026-12-04", "to": "2026-12-04"}).data
    assert only_the_4th["totals"]["paid_orders"] == 0
    top = get(boss, TOP_ITEMS, **{"from": "2026-12-05", "to": "2026-12-05"}).data
    assert [(i["name"], i["quantity_sold"]) for i in top["items"]] == [("Suya", 3)]
    assert get(boss, TOP_ITEMS, **{"from": "2026-12-04", "to": "2026-12-04"}).data["items"] == []


def test_order_paid_just_before_lagos_midnight_stays_on_that_day(boss, dishes):
    # 23:59 Lagos is 22:59 UTC, the same date in both; it must not slip forward.
    paid_order(lagos(date(2026, 12, 4), "23:59"), (dishes["zobo"], 1, "800"))
    data = get(boss, SALES, **{"from": "2026-12-04", "to": "2026-12-05"}).data
    assert [d["paid_orders"] for d in data["days"]] == [1, 0]


# --- the date range -----------------------------------------------------------


def test_only_from_runs_until_today(boss):
    data = get(boss, SALES, **{"from": "2026-12-07"}).data
    assert (data["from"], data["to"]) == ("2026-12-07", "2026-12-09")
    assert len(data["days"]) == 3


def test_only_to_is_that_one_day(boss):
    data = get(boss, SALES, to="2026-11-20").data
    assert (data["from"], data["to"]) == ("2026-11-20", "2026-11-20")


def test_92_days_is_the_longest_range(boss):
    ok = get(boss, SALES, **{"from": "2026-09-09", "to": "2026-12-09"})
    assert ok.status_code == 200
    assert len(ok.data["days"]) == 92
    too_long = get(boss, SALES, **{"from": "2026-09-08", "to": "2026-12-09"})
    assert too_long.status_code == 400
    assert too_long.data == {"to": ["The range can be at most 92 days."]}


@pytest.mark.parametrize("url", [SALES, TOP_ITEMS])
def test_from_after_to_is_400(boss, url):
    response = get(boss, url, **{"from": "2026-12-09", "to": "2026-12-08"})
    assert response.status_code == 400
    assert "from" in response.data


@pytest.mark.parametrize(
    "params",
    [{"from": "09/12/2026"}, {"to": "2026-13-01"}, {"from": "yesterday"}],
)
@pytest.mark.parametrize("url", [SALES, TOP_ITEMS])
def test_bad_dates_are_400(boss, url, params):
    assert get(boss, url, **params).status_code == 400


# --- top items ----------------------------------------------------------------


@pytest.fixture
def week_of_sales(dishes):
    day = date(2026, 12, 7)
    paid_order(lagos(day, "12:00"), (dishes["zobo"], 6, "800"), (dishes["jollof"], 1, "3500"))
    paid_order(lagos(day, "13:00"), (dishes["jollof"], 2, "3500"), (dishes["suya"], 1, "2500"))
    paid_order(lagos(day, "14:00"), (dishes["suya"], 1, "2500"))
    # Not paid, or paid outside the range: not counted.
    paid_order(lagos(day, "15:00"), (dishes["suya"], 20, "2500"), status=OrderStatus.SERVED)
    paid_order(lagos(date(2026, 11, 1), "12:00"), (dishes["suya"], 20, "2500"))
    return dishes


def test_top_items_ranked_by_quantity(boss, week_of_sales):
    data = get(boss, TOP_ITEMS, **{"from": "2026-12-01", "to": "2026-12-09"}).data
    assert data["by"] == "quantity"
    assert data["limit"] == 10
    assert [
        (i["name"], i["category"], i["quantity_sold"], i["revenue"], i["orders"])
        for i in data["items"]
    ] == [
        ("Zobo", "Drinks", 6, "4800.00", 1),
        ("Jollof Rice", "Mains", 3, "10500.00", 2),
        ("Suya", "Mains", 2, "5000.00", 2),
    ]


def test_top_items_ranked_by_revenue(boss, week_of_sales):
    data = get(boss, TOP_ITEMS, **{"from": "2026-12-01", "by": "revenue"}).data
    assert [i["name"] for i in data["items"]] == ["Jollof Rice", "Suya", "Zobo"]


def test_top_items_limit(boss, week_of_sales):
    data = get(boss, TOP_ITEMS, **{"from": "2026-12-01", "limit": 2}).data
    assert [i["name"] for i in data["items"]] == ["Zobo", "Jollof Rice"]


def test_top_items_default_to_today(boss, week_of_sales, dishes):
    paid_order(lagos(TODAY, "12:00"), (dishes["suya"], 1, "2500"))
    data = boss.get(TOP_ITEMS).data
    assert [(i["name"], i["quantity_sold"]) for i in data["items"]] == [("Suya", 1)]


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"limit": "x"}, {"by": "name"}])
def test_bad_limit_or_ordering_is_400(boss, params):
    assert get(boss, TOP_ITEMS, **params).status_code == 400


# --- stock alerts -------------------------------------------------------------


def ingredient(name, stock, threshold, unit="g"):
    return Ingredient.objects.create(
        name=name, unit=unit, stock_quantity=D(stock), low_stock_threshold=D(threshold)
    )


def recipe(dish, *lines):
    for ing, quantity in lines:
        RecipeItem.objects.create(menu_item=dish, ingredient=ing, quantity=D(quantity))


def test_stock_alerts(boss, dishes):
    rice = ingredient("Rice", "200", "1000")  # low, and short for jollof
    pepper = ingredient("Pepper", "50", "50")  # exactly at the threshold: low
    oil = ingredient("Oil", "5000", "500", unit="ml")  # fine
    beef = ingredient("Beef", "100", "0")  # not low, but short for suya
    recipe(dishes["jollof"], (rice, "300"), (pepper, "20"), (oil, "50"))
    recipe(dishes["suya"], (beef, "250"), (pepper, "60"))
    recipe(dishes["zobo"], (pepper, "1"))  # can still be made

    data = boss.get(STOCK_ALERTS).data

    assert [
        (i["name"], i["stock_quantity"], i["low_stock_threshold"])
        for i in data["low_stock_ingredients"]
    ] == [("Pepper", "50.000", "50.000"), ("Rice", "200.000", "1000.000")]
    assert data["unavailable_menu_items"] == [
        {
            "menu_item_id": dishes["jollof"].pk,
            "name": "Jollof Rice",
            "category": "Mains",
            "short_ingredients": [
                {
                    "ingredient_id": rice.pk,
                    "ingredient": "Rice",
                    "unit": "g",
                    "needed_per_portion": "300.000",
                    "available": "200.000",
                }
            ],
        },
        {
            "menu_item_id": dishes["suya"].pk,
            "name": "Suya",
            "category": "Mains",
            "short_ingredients": [
                {
                    "ingredient_id": beef.pk,
                    "ingredient": "Beef",
                    "unit": "g",
                    "needed_per_portion": "250.000",
                    "available": "100.000",
                },
                {
                    "ingredient_id": pepper.pk,
                    "ingredient": "Pepper",
                    "unit": "g",
                    "needed_per_portion": "60.000",
                    "available": "50.000",
                },
            ],
        },
    ]


def test_stock_alerts_leave_out_dishes_not_on_the_menu(boss, dishes):
    rice = ingredient("Rice", "0", "0")
    recipe(dishes["jollof"], (rice, "300"))
    recipe(dishes["zobo"], (rice, "1"))
    MenuItem.objects.filter(pk=dishes["jollof"].pk).update(is_active=False)
    MenuCategory.objects.filter(name="Drinks").update(is_active=False)
    assert boss.get(STOCK_ALERTS).data["unavailable_menu_items"] == []


def test_stock_alerts_empty_when_all_is_well(boss, dishes):
    rice = ingredient("Rice", "5000", "1000")
    recipe(dishes["jollof"], (rice, "300"))
    assert boss.get(STOCK_ALERTS).data == {
        "low_stock_ingredients": [],
        "unavailable_menu_items": [],
    }


# --- fixed query counts -------------------------------------------------------


def busy_month(dishes):
    """Many paid orders over many days, and several short dishes."""
    for day in range(1, 29):
        for hour in (12, 19):
            paid_order(
                lagos(date(2026, 11, day), f"{hour}:00"),
                (dishes["jollof"], 1, "3500"),
                (dishes["zobo"], 2, "800"),
            )
    empty = ingredient("Empty", "0", "10")
    for dish in dishes.values():
        recipe(dish, (empty, "1"))
    for n in range(5):
        ingredient(f"Low {n}", "1", "5")


@pytest.mark.parametrize(
    ("url", "params", "queries"),
    [
        (SALES, {"from": "2026-11-01", "to": "2026-11-30"}, 1),
        (TOP_ITEMS, {"from": "2026-11-01", "to": "2026-11-30"}, 1),
        (STOCK_ALERTS, {}, 2),
    ],
    ids=["sales", "top-items", "stock-alerts"],
)
def test_reports_run_a_fixed_number_of_queries(
    boss, dishes, django_assert_num_queries, url, params, queries
):
    with django_assert_num_queries(queries):
        small = get(boss, url, **params)
    busy_month(dishes)
    with django_assert_num_queries(queries):
        big = get(boss, url, **params)
    assert small.status_code == big.status_code == 200
    assert big.data != small.data  # the bigger data set really was read
