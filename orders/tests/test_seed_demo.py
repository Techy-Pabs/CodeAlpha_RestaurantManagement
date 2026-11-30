"""The demo data command: what it creates, that the ledger adds up, and resets."""

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import Decimal
from io import StringIO
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import authenticate, get_user_model
from django.core.management import CommandError, call_command
from django.db.models import Sum
from django.urls import reverse
from rest_framework.test import APIClient

from menu import stock
from menu.models import Ingredient, MenuCategory, MenuItem, RecipeItem, StockMovement, StockReason
from orders import workflow
from orders.models import Order, OrderItem, OrderStatusChange
from orders.services import place_order
from tables.models import Reservation, ReservationStatus, Table

User = get_user_model()
pytestmark = pytest.mark.django_db

LAGOS = ZoneInfo("Africa/Lagos")
NOW = datetime(2026, 12, 9, 15, 0, tzinfo=LAGOS)
DEMO_PASSWORD = "Demo-Pass-For-Tests-1"
USERNAMES = [
    "manager_ngozi",
    "staff_tunde",
    "staff_halima",
    "customer_ada",
    "customer_emeka",
    "customer_bisi",
]


@pytest.fixture(autouse=True)
def frozen_now(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


@pytest.fixture
def demo_env(settings, monkeypatch):
    settings.DEBUG = True
    monkeypatch.setenv("DEMO_PASSWORD", DEMO_PASSWORD)


def seed(*args):
    out = StringIO()
    call_command("seed_demo", *args, stdout=out)
    return out.getvalue()


def snapshot():
    """Everything the command creates, in a comparable form (no ids)."""
    return {
        "users": sorted(User.objects.values_list("username", "role", "is_active")),
        "tables": list(
            Table.objects.order_by("number").values_list("number", "seats", "is_active")
        ),
        "categories": sorted(MenuCategory.objects.values_list("name", "position", "is_active")),
        "dishes": sorted(
            MenuItem.objects.values_list("name", "category__name", "price", "is_active")
        ),
        "recipes": sorted(
            RecipeItem.objects.values_list("menu_item__name", "ingredient__name", "quantity")
        ),
        "stock": sorted(
            Ingredient.objects.values_list("name", "unit", "stock_quantity", "low_stock_threshold")
        ),
        "movements": sorted(
            StockMovement.objects.values_list("ingredient__name", "change", "reason", "created_at")
        ),
        "reservations": sorted(
            Reservation.objects.values_list(
                "customer__username", "table__number", "starts_at", "party_size", "status"
            )
        ),
        "orders": sorted(
            Order.objects.values_list(
                "table__number", "status", "created_by__username", "created_at", "paid_at"
            )
        ),
        "items": sorted(
            OrderItem.objects.values_list("order__created_at", "menu_item__name", "quantity")
        ),
        "history": OrderStatusChange.objects.count(),
    }


# --- what it creates ----------------------------------------------------------


def test_creates_the_demo_restaurant(demo_env):
    output = seed()
    assert "Demo data ready" in output
    assert DEMO_PASSWORD not in output  # never echo the password

    assert sorted(User.objects.values_list("role", flat=True)) == sorted(
        ["manager", "staff", "staff", "customer", "customer", "customer"]
    )
    seats = list(Table.objects.values_list("seats", flat=True))
    assert len(seats) == 8 and len(set(seats)) >= 4
    assert MenuCategory.objects.count() == 4
    for name in ("Jollof", "Fried Rice", "Pounded Yam and Egusi", "Suya", "Pepper Soup"):
        assert MenuItem.objects.filter(name__icontains=name).exists(), name
    for name in ("Chapman", "Zobo"):
        assert MenuItem.objects.filter(name=name).exists()
    # Every dish has a real recipe of at least one ingredient.
    assert not MenuItem.objects.filter(recipe_items__isnull=True).exists()


def test_one_dish_is_unavailable_and_a_couple_of_ingredients_are_low(demo_env):
    seed()
    alerts = _client("manager_ngozi").get(reverse("reports:stock-alerts")).data
    unavailable = alerts["unavailable_menu_items"]
    assert [d["name"] for d in unavailable] == ["Goat Meat Pepper Soup"]
    assert [s["ingredient"] for s in unavailable[0]["short_ingredients"]] == ["Goat meat"]
    low = [i["name"] for i in alerts["low_stock_ingredients"]]
    assert "Goat meat" in low and "Ugwu leaves" in low
    # One more is close to its threshold without being under it yet.
    zobo = Ingredient.objects.get(name__startswith="Zobo leaves")
    assert zobo.low_stock_threshold < zobo.stock_quantity <= zobo.low_stock_threshold * 2

    menu = APIClient().get(reverse("menu:menu")).data
    flags = {item["name"]: item["is_available"] for c in menu for item in c["items"]}
    assert [name for name, ok in flags.items() if not ok] == ["Goat Meat Pepper Soup"]


def test_upcoming_reservations(demo_env):
    seed()
    upcoming = Reservation.objects.filter(status=ReservationStatus.BOOKED, starts_at__gt=NOW)
    assert upcoming.count() >= 5
    assert set(upcoming.values_list("customer__role", flat=True)) == {"customer"}
    assert Reservation.objects.filter(status=ReservationStatus.COMPLETED).exists()
    assert not Reservation.objects.filter(status=ReservationStatus.BOOKED, starts_at__lt=NOW)
    for reservation in Reservation.objects.select_related("table"):
        assert reservation.party_size <= reservation.table.seats


def test_paid_orders_cover_each_of_the_last_14_days(demo_env):
    seed()
    response = _client("manager_ngozi").get(
        reverse("reports:sales"),
        {"from": (NOW.date() - timedelta(days=15)).isoformat(), "to": NOW.date().isoformat()},
    )
    days = response.data["days"]
    assert len(days) == 16  # the day before the history, 14 days, today
    assert all(day["paid_orders"] >= 1 for day in days[1:]), days
    assert days[-1]["paid_orders"] == 2  # today
    assert days[0]["paid_orders"] == 0  # the day before the history starts
    top = _client("manager_ngozi").get(reverse("reports:top-items"), {"from": days[1]["date"]})
    assert len(top.data["items"]) == 10
    statuses = set(Order.objects.values_list("status", flat=True))
    assert statuses == {"placed", "preparing", "served", "paid", "cancelled"}


def test_order_history_follows_the_workflow(demo_env):
    seed()
    for order in Order.objects.prefetch_related("status_changes"):
        steps = list(order.status_changes.order_by("created_at", "pk"))
        assert steps[0].from_status == "" and steps[0].to_status == "placed"
        assert steps[0].created_at == order.created_at
        for before, after in zip(steps, steps[1:], strict=False):
            assert after.from_status == before.to_status
            assert after.to_status in workflow.allowed_moves(before.to_status)
            assert after.created_at > before.created_at
        assert steps[-1].to_status == order.status
        assert (order.paid_at is not None) == (order.status == "paid")
        assert order.created_at <= NOW


# --- the stock ledger ---------------------------------------------------------


def test_movements_add_up_to_each_ingredients_stock(demo_env):
    seed()
    for ingredient in Ingredient.objects.all():
        total = ingredient.movements.aggregate(total=Sum("change"))["total"]
        assert total == ingredient.stock_quantity, ingredient.name


def test_each_order_took_exactly_what_its_recipes_say(demo_env):
    seed()
    recipes = defaultdict(dict)
    for line in RecipeItem.objects.all():
        recipes[line.menu_item_id][line.ingredient_id] = line.quantity
    for order in Order.objects.prefetch_related("items", "stock_movements"):
        needs = defaultdict(Decimal)
        for item in order.items.all():
            for ingredient_id, per_portion in recipes[item.menu_item_id].items():
                needs[ingredient_id] += per_portion * item.quantity
        taken = defaultdict(Decimal)
        given_back = defaultdict(Decimal)
        for movement in order.stock_movements.all():
            if movement.reason == StockReason.ORDER:
                taken[movement.ingredient_id] -= movement.change
            else:
                given_back[movement.ingredient_id] += movement.change
        assert taken == needs, order
        assert given_back == (needs if order.status == "cancelled" else {}), order


def test_items_keep_the_menu_price(demo_env):
    seed()
    for item in OrderItem.objects.select_related("menu_item"):
        assert item.unit_price == item.menu_item.price


def test_cancelling_a_seeded_order_gives_back_its_stock(demo_env):
    seed()
    order = Order.objects.get(status="placed")
    before = dict(Ingredient.objects.values_list("pk", "stock_quantity"))
    taken = {
        m.ingredient_id: -m.change for m in order.stock_movements.filter(reason=StockReason.ORDER)
    }
    workflow.move(order.pk, "cancelled", by=order.created_by)
    after = dict(Ingredient.objects.values_list("pk", "stock_quantity"))
    for pk, amount in taken.items():
        assert after[pk] == before[pk] + amount


# --- running it again ---------------------------------------------------------


def test_running_twice_gives_the_same_state(demo_env):
    seed()
    first = snapshot()
    seed()
    assert snapshot() == first


def test_rerun_resets_what_visitors_changed(demo_env):
    seed()
    first = snapshot()

    staff = User.objects.get(username="staff_tunde")
    manager = User.objects.get(username="manager_ngozi")
    jollof = MenuItem.objects.get(name="Jollof Rice and Chicken")
    place_order(table=Table.objects.get(number=4), lines=[(jollof, 3)], by=staff)
    workflow.move(Order.objects.filter(status="served").first().pk, "paid", by=staff)
    stock.restock(Ingredient.objects.get(name="Goat meat").pk, Decimal("5000"), by=manager)
    MenuItem.objects.filter(pk=jollof.pk).update(price=Decimal("9999"), is_active=False)
    RecipeItem.objects.filter(menu_item=jollof).first().delete()
    Table.objects.filter(number=8).update(seats=12, is_active=False)
    Reservation.objects.filter(status="booked").update(status="cancelled")
    User.objects.filter(username="customer_ada").update(is_active=False, role="staff")
    MenuCategory.objects.filter(name="Drinks").update(is_active=False)

    seed()
    assert snapshot() == first


def test_rerun_leaves_other_data_alone(demo_env, django_user_model):
    seed()
    visitor = django_user_model.objects.create_user(
        username="visitor", email="v@example.com", password="x-Pass-1234", role="customer"
    )
    own = Ingredient.objects.create(name="Visitor salt", unit="g", stock_quantity=Decimal("10"))
    seed()
    assert User.objects.filter(pk=visitor.pk).exists()
    assert Ingredient.objects.get(pk=own.pk).stock_quantity == Decimal("10")


def test_demo_users_can_log_in_with_demo_password(demo_env):
    seed()
    for username in USERNAMES:
        assert authenticate(username=username, password=DEMO_PASSWORD) is not None, username


def test_rerun_picks_up_new_password(demo_env, monkeypatch):
    seed()
    monkeypatch.setenv("DEMO_PASSWORD", "A-Different-Pass-2")
    seed()
    assert authenticate(username="staff_halima", password="A-Different-Pass-2") is not None
    assert authenticate(username="staff_halima", password=DEMO_PASSWORD) is None


# --- safety -------------------------------------------------------------------


def test_refuses_when_debug_is_false(settings, monkeypatch):
    settings.DEBUG = False
    monkeypatch.setenv("DEMO_PASSWORD", DEMO_PASSWORD)
    with pytest.raises(CommandError, match="--force"):
        seed()
    assert not User.objects.exists()


def test_force_runs_when_debug_is_false(settings, monkeypatch):
    settings.DEBUG = False
    monkeypatch.setenv("DEMO_PASSWORD", DEMO_PASSWORD)
    seed("--force")
    assert MenuItem.objects.count() == 11


@pytest.mark.parametrize("value", [None, ""])
def test_requires_demo_password(settings, monkeypatch, value):
    settings.DEBUG = True
    if value is None:
        monkeypatch.delenv("DEMO_PASSWORD", raising=False)
    else:
        monkeypatch.setenv("DEMO_PASSWORD", value)
    with pytest.raises(CommandError, match="DEMO_PASSWORD"):
        seed()
    assert not User.objects.exists()


def test_seeding_uses_a_bounded_number_of_queries(demo_env, django_assert_max_num_queries):
    # The ~60 fixed rows (users, tables, menu, ingredients) are upserted one
    # by one; the history (over 100 orders, hundreds of items and movements)
    # is written in bulk, so a wake-up on a remote database stays quick.
    with django_assert_max_num_queries(400):
        seed()
    assert Order.objects.count() > 100
    assert StockMovement.objects.count() > 500


def _client(username):
    client = APIClient()
    client.force_authenticate(User.objects.get(username=username))
    return client
