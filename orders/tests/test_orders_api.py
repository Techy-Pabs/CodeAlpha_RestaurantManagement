"""Placing orders, reading them, and moving them through the workflow."""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.db.models import Sum
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from menu.models import Ingredient, MenuCategory, StockMovement, StockReason
from orders.models import Order, OrderItem, OrderStatus

from .conftest import client_for, dish, stock_of

pytestmark = pytest.mark.django_db

ORDERS = reverse("orders:order-list")
LAGOS = ZoneInfo("Africa/Lagos")
D = Decimal


def detail_url(pk):
    return reverse("orders:order-detail", args=[pk])


def status_url(pk):
    return reverse("orders:order-status", args=[pk])


def order(client, table, *lines):
    items = [{"menu_item_id": item.id, "quantity": quantity} for item, quantity in lines]
    return client.post(ORDERS, {"table_id": table.id, "items": items}, format="json")


def advance(client, pk, new_status, **extra):
    return client.post(status_url(pk), {"status": new_status, **extra}, format="json")


# --- who may use orders -------------------------------------------------------


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", ORDERS),
        ("post", ORDERS),
        ("get", reverse("orders:order-detail", args=[1])),
        ("post", reverse("orders:order-status", args=[1])),
    ],
)
def test_customers_get_403_everywhere(customer, method, url):
    response = getattr(client_for(customer), method)(url, {}, format="json")
    assert response.status_code == 403
    assert response.data["detail"] == "Only staff and managers can do this."


def test_anonymous_gets_401(api_client):
    assert api_client.get(ORDERS).status_code == 401


def test_managers_can_place_orders(manager, kitchen):
    response = order(client_for(manager), kitchen["table"], (kitchen["water"], 1))
    assert response.status_code == 201


# --- placing an order ---------------------------------------------------------


def test_order_takes_stock_per_ingredient_and_returns_the_total(waiter, staff_member, kitchen):
    k = kitchen
    response = order(waiter, k["table"], (k["jollof"], 2), (k["chicken_plate"], 1), (k["water"], 3))

    assert response.status_code == 201
    data = response.data
    assert data["status"] == "placed"
    assert data["table"] == {"id": k["table"].id, "number": 1}
    assert data["created_by"] == {"id": staff_member.id, "username": "tunde"}
    # 2 × 3500 + 1 × 5000 + 3 × 300
    assert data["total"] == "12900.00"
    assert [
        (i["name"], i["quantity"], i["unit_price"], i["line_total"]) for i in data["items"]
    ] == [
        ("Jollof Rice", 2, "3500.00", "7000.00"),
        ("Chicken and Rice", 1, "5000.00", "5000.00"),
        ("Water", 3, "300.00", "900.00"),
    ]
    assert data["allowed_moves"] == ["preparing", "cancelled"]
    [created] = data["status_history"]
    assert created["from_status"] == "" and created["to_status"] == "placed"

    # rice 2×300 + 100 = 700; oil 2×50 + 20 = 120; chicken 1
    assert stock_of(k["rice"], k["oil"], k["chicken"]) == [D("300"), D("380"), D("3")]
    movements = StockMovement.objects.filter(order_id=data["id"]).order_by("ingredient__name")
    assert [(m.ingredient.name, m.change, m.reason, m.created_by) for m in movements] == [
        ("Chicken", D("-1"), StockReason.ORDER, staff_member),
        ("Oil", D("-120"), StockReason.ORDER, staff_member),
        ("Rice", D("-700"), StockReason.ORDER, staff_member),
    ]


def test_duplicate_dishes_are_merged(waiter, kitchen):
    k = kitchen
    response = order(waiter, k["table"], (k["jollof"], 1), (k["water"], 1), (k["jollof"], 2))
    assert response.status_code == 201
    assert [(i["name"], i["quantity"]) for i in response.data["items"]] == [
        ("Jollof Rice", 3),
        ("Water", 1),
    ]
    assert stock_of(k["rice"]) == [D("100")]


def test_unit_price_is_copied_so_later_price_changes_dont_rewrite_the_bill(waiter, kitchen):
    k = kitchen
    pk = order(waiter, k["table"], (k["jollof"], 1)).data["id"]
    k["jollof"].price = D("9999.00")
    k["jollof"].save()
    response = waiter.get(detail_url(pk))
    assert response.data["items"][0]["unit_price"] == "3500.00"
    assert response.data["total"] == "3500.00"


def test_exactly_enough_stock_is_fine_and_leaves_zero(waiter, kitchen):
    k = kitchen
    assert order(waiter, k["table"], (k["chicken_plate"], 4)).status_code == 201
    assert stock_of(k["chicken"]) == [D("0")]


def test_short_order_is_409_lists_every_shortage_and_changes_nothing(waiter, kitchen):
    k = kitchen
    before = stock_of(k["rice"], k["oil"], k["chicken"])

    # rice 3×300 + 5×100 = 1400 (have 1000); chicken 5 (have 4); oil 250 ok
    response = order(waiter, k["table"], (k["jollof"], 3), (k["chicken_plate"], 5))

    assert response.status_code == 409
    assert response.data == {
        "detail": "Not enough stock for this order.",
        "shortages": [
            {
                "ingredient_id": k["rice"].id,
                "ingredient": "Rice",
                "unit": "g",
                "needed": "1400.000",
                "available": "1000.000",
            },
            {
                "ingredient_id": k["chicken"].id,
                "ingredient": "Chicken",
                "unit": "pcs",
                "needed": "5.000",
                "available": "4.000",
            },
        ],
    }
    assert stock_of(k["rice"], k["oil"], k["chicken"]) == before
    assert not Order.objects.exists()
    assert not OrderItem.objects.exists()
    assert not StockMovement.objects.exists()


def test_shortage_counts_the_whole_order_not_each_line(waiter, kitchen):
    """Each dish alone fits; together they need 1200 g of rice."""
    k = kitchen
    response = order(waiter, k["table"], (k["jollof"], 3), (k["chicken_plate"], 3))
    assert response.status_code == 409
    assert [s["ingredient"] for s in response.data["shortages"]] == ["Rice"]


def test_stock_never_goes_negative(waiter, kitchen):
    k = kitchen
    codes = [order(waiter, k["table"], (k["jollof"], 1)).status_code for _ in range(5)]
    assert codes == [201, 201, 201, 409, 409]  # 1000 g of rice, 300 g a plate
    assert stock_of(k["rice"]) == [D("100")]
    assert Ingredient.objects.filter(stock_quantity__lt=0).count() == 0


def test_ledger_always_matches_stock(waiter, manager, kitchen):
    k = kitchen
    for ing in (k["rice"], k["oil"], k["chicken"]):  # opening stock as an adjustment
        StockMovement.objects.create(
            ingredient=ing, change=ing.stock_quantity, reason=StockReason.ADJUSTMENT
        )
    first = order(waiter, k["table"], (k["jollof"], 2), (k["chicken_plate"], 1)).data["id"]
    order(waiter, k["table"], (k["chicken_plate"], 2))
    advance(waiter, first, "cancelled")
    for ing in Ingredient.objects.all():
        total = ing.movements.aggregate(t=Sum("change"))["t"]
        assert total == ing.stock_quantity, ing.name


# --- placing an order: validation ---------------------------------------------


def test_table_and_items_are_required(waiter):
    response = waiter.post(ORDERS, {}, format="json")
    assert response.status_code == 400
    assert set(response.data) == {"table_id", "items"}


def test_empty_items_is_400(waiter, kitchen):
    response = waiter.post(ORDERS, {"table_id": kitchen["table"].id, "items": []}, format="json")
    assert response.status_code == 400
    assert "items" in response.data


def test_inactive_table_is_400(waiter, kitchen):
    k = kitchen
    k["table"].is_active = False
    k["table"].save()
    response = order(waiter, k["table"], (k["water"], 1))
    assert response.status_code == 400
    assert response.data["table_id"] == ["No active table with that id."]


def test_unknown_table_is_400(waiter, kitchen):
    response = waiter.post(
        ORDERS,
        {"table_id": 999, "items": [{"menu_item_id": kitchen["water"].id, "quantity": 1}]},
        format="json",
    )
    assert response.status_code == 400
    assert "table_id" in response.data


def test_inactive_or_unknown_dish_is_400(waiter, kitchen):
    k = kitchen
    retired = dish("Retired", "100.00", is_active=False)
    hidden = dish(
        "Hidden", "100.00", category=MenuCategory.objects.create(name="Old", is_active=False)
    )
    response = waiter.post(
        ORDERS,
        {
            "table_id": k["table"].id,
            "items": [
                {"menu_item_id": k["water"].id, "quantity": 1},
                {"menu_item_id": retired.id, "quantity": 1},
                {"menu_item_id": hidden.id, "quantity": 1},
                {"menu_item_id": 999, "quantity": 1},
            ],
        },
        format="json",
    )
    assert response.status_code == 400
    assert response.data["items"] == [f"Not on the menu: {retired.id}, {hidden.id}, 999."]
    assert not Order.objects.exists()


@pytest.mark.parametrize("quantity", [0, -1, 101, "two"])
def test_bad_quantity_is_400(waiter, kitchen, quantity):
    response = waiter.post(
        ORDERS,
        {
            "table_id": kitchen["table"].id,
            "items": [{"menu_item_id": kitchen["water"].id, "quantity": quantity}],
        },
        format="json",
    )
    assert response.status_code == 400
    assert "items" in response.data


def test_merged_quantity_over_100_is_400(waiter, kitchen):
    k = kitchen
    response = order(waiter, k["table"], (k["water"], 60), (k["water"], 41))
    assert response.status_code == 400
    assert "At most 100" in str(response.data["items"][0])


def test_missing_menu_item_id_is_400(waiter, kitchen):
    response = waiter.post(
        ORDERS, {"table_id": kitchen["table"].id, "items": [{"quantity": 1}]}, format="json"
    )
    assert response.status_code == 400


# --- reading orders -----------------------------------------------------------


def test_list_newest_first_with_status_filter(waiter, kitchen):
    k = kitchen
    first = order(waiter, k["table"], (k["water"], 1)).data["id"]
    second = order(waiter, k["table"], (k["water"], 2)).data["id"]
    advance(waiter, first, "preparing")

    everything = waiter.get(ORDERS).data["results"]
    assert [o["id"] for o in everything] == [second, first]
    assert everything[0]["total"] == "600.00"
    preparing = waiter.get(ORDERS, {"status": "preparing"}).data["results"]
    assert [o["id"] for o in preparing] == [first]


def test_date_filter_uses_the_lagos_day(waiter, kitchen):
    k = kitchen
    late = Order.objects.create(table=k["table"])
    early = Order.objects.create(table=k["table"])
    # 23:30 UTC on 1 Dec is 00:30 on 2 Dec in Lagos.
    Order.objects.filter(pk=late.pk).update(
        created_at=datetime(2026, 12, 1, 23, 30, tzinfo=ZoneInfo("UTC"))
    )
    Order.objects.filter(pk=early.pk).update(created_at=datetime(2026, 12, 1, 22, 30, tzinfo=LAGOS))
    response = waiter.get(ORDERS, {"date": "2026-12-02"})
    assert [o["id"] for o in response.data["results"]] == [late.pk]


@pytest.mark.parametrize(("param", "value"), [("status", "eaten"), ("date", "yesterday")])
def test_bad_list_filter_is_400(waiter, param, value):
    response = waiter.get(ORDERS, {param: value})
    assert response.status_code == 400
    assert param in response.data


def test_list_query_count_is_fixed(waiter, kitchen, django_assert_num_queries):
    k = kitchen
    for _ in range(2):
        order(waiter, k["table"], (k["water"], 1), (k["jollof"], 1))
    # count, orders (+table, created_by), items (+menu_item), history (+changed_by)
    with django_assert_num_queries(4):
        waiter.get(ORDERS)
    for _ in range(3):
        order(waiter, k["table"], (k["water"], 1))
    with django_assert_num_queries(4):
        assert len(waiter.get(ORDERS).data["results"]) == 5


def test_detail_and_404(waiter, kitchen):
    k = kitchen
    pk = order(waiter, k["table"], (k["water"], 1)).data["id"]
    response = waiter.get(detail_url(pk))
    assert response.status_code == 200
    assert response.data["id"] == pk
    assert waiter.get(detail_url(999)).status_code == 404


# --- the workflow -------------------------------------------------------------


def test_full_journey_to_paid(waiter, staff_member, kitchen, monkeypatch):
    k = kitchen
    pk = order(waiter, k["table"], (k["jollof"], 1)).data["id"]
    assert advance(waiter, pk, "preparing").data["allowed_moves"] == ["served"]
    assert advance(waiter, pk, "served").data["allowed_moves"] == ["paid"]

    paid_moment = datetime(2026, 12, 2, 21, 15, tzinfo=LAGOS)
    monkeypatch.setattr("django.utils.timezone.now", lambda: paid_moment)
    response = advance(waiter, pk, "paid", note="Card")

    assert response.status_code == 200
    assert response.data["status"] == "paid"
    assert response.data["paid_at"] == "2026-12-02T21:15:00+01:00"
    assert response.data["allowed_moves"] == []
    history = [(h["from_status"], h["to_status"]) for h in response.data["status_history"]]
    assert history == [
        ("", "placed"),
        ("placed", "preparing"),
        ("preparing", "served"),
        ("served", "paid"),
    ]
    assert response.data["status_history"][-1]["note"] == "Card"
    assert response.data["status_history"][-1]["changed_by"]["id"] == staff_member.id
    # Paying doesn't touch stock.
    assert stock_of(k["rice"]) == [D("700")]


@pytest.mark.parametrize(
    ("path", "wanted", "allowed"),
    [
        ([], "served", ["preparing", "cancelled"]),
        ([], "paid", ["preparing", "cancelled"]),
        ([], "placed", ["preparing", "cancelled"]),
        (["preparing"], "cancelled", ["served"]),
        (["preparing"], "paid", ["served"]),
        (["preparing", "served"], "cancelled", ["paid"]),
        (["preparing", "served"], "preparing", ["paid"]),
        (["preparing", "served", "paid"], "cancelled", []),
        (["cancelled"], "preparing", []),
    ],
)
def test_other_moves_are_400_with_allowed_moves(waiter, kitchen, path, wanted, allowed):
    k = kitchen
    pk = order(waiter, k["table"], (k["water"], 1)).data["id"]
    for step in path:
        assert advance(waiter, pk, step).status_code == 200
    current = Order.objects.get(pk=pk).status

    response = advance(waiter, pk, wanted)

    assert response.status_code == 400
    assert response.data["current_status"] == current
    assert response.data["allowed_moves"] == allowed
    assert Order.objects.get(pk=pk).status == current


def test_unknown_status_value_is_400(waiter, kitchen):
    pk = order(waiter, kitchen["table"], (kitchen["water"], 1)).data["id"]
    response = advance(waiter, pk, "eaten")
    assert response.status_code == 400
    assert "status" in response.data


def test_status_of_unknown_order_is_404(waiter):
    assert advance(waiter, 999, "preparing").status_code == 404


def test_cancelling_restores_stock_exactly(waiter, staff_member, kitchen):
    k = kitchen
    before = stock_of(k["rice"], k["oil"], k["chicken"])
    pk = order(waiter, k["table"], (k["jollof"], 2), (k["chicken_plate"], 3)).data["id"]
    assert stock_of(k["rice"], k["oil"], k["chicken"]) != before

    response = advance(waiter, pk, "cancelled", note="Guest left")

    assert response.status_code == 200
    assert response.data["status"] == "cancelled"
    assert stock_of(k["rice"], k["oil"], k["chicken"]) == before
    given_back = StockMovement.objects.filter(order_id=pk, reason=StockReason.ORDER_CANCELLED)
    assert sorted((m.ingredient.name, m.change) for m in given_back) == [
        ("Chicken", D("3")),
        ("Oil", D("160")),
        ("Rice", D("900")),
    ]
    assert {m.created_by for m in given_back} == {staff_member}


def test_cancel_gives_back_what_was_taken_even_if_the_recipe_changed(waiter, kitchen):
    k = kitchen
    pk = order(waiter, k["table"], (k["jollof"], 1)).data["id"]
    k["jollof"].recipe_items.filter(ingredient=k["rice"]).update(quantity=D("10"))
    advance(waiter, pk, "cancelled")
    assert stock_of(k["rice"]) == [D("1000")]


def test_cancelling_an_order_without_recipes_is_fine(waiter, kitchen):
    pk = order(waiter, kitchen["table"], (kitchen["water"], 2)).data["id"]
    assert advance(waiter, pk, "cancelled").status_code == 200
    assert not StockMovement.objects.exists()


def test_cancelled_stock_can_be_ordered_again(waiter, kitchen):
    k = kitchen
    pk = order(waiter, k["table"], (k["chicken_plate"], 4)).data["id"]
    assert order(waiter, k["table"], (k["chicken_plate"], 1)).status_code == 409
    advance(waiter, pk, "cancelled")
    assert order(waiter, k["table"], (k["chicken_plate"], 4)).status_code == 201


def test_move_locks_the_order_row_first(waiter, kitchen):
    pk = order(waiter, kitchen["table"], (kitchen["jollof"], 1)).data["id"]
    with CaptureQueriesContext(connection) as ctx:
        advance(waiter, pk, "cancelled")
    locks = [q["sql"] for q in ctx.captured_queries if "FOR UPDATE" in q["sql"]]
    assert '"orders_order"' in locks[0]
    assert '"menu_ingredient"' in locks[1]


def test_placing_locks_ingredients_in_id_order(waiter, kitchen):
    with CaptureQueriesContext(connection) as ctx:
        order(waiter, kitchen["table"], (kitchen["chicken_plate"], 1))
    [lock] = [q["sql"] for q in ctx.captured_queries if "FOR UPDATE" in q["sql"]]
    assert '"menu_ingredient"' in lock and 'ORDER BY "menu_ingredient"."id" ASC' in lock


def test_creator_deleted_keeps_the_order(django_user_model, kitchen):
    temp = django_user_model.objects.create_user(
        username="temp", email="temp@example.com", password="x", role="staff"
    )
    pk = order(client_for(temp), kitchen["table"], (kitchen["water"], 1)).data["id"]
    temp.delete()
    assert Order.objects.get(pk=pk).created_by is None
    assert Order.objects.get(pk=pk).status == OrderStatus.PLACED
