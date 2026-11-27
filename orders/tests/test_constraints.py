"""Every database rule on Order and OrderItem rejects bad data."""

from contextlib import contextmanager
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from menu.models import MenuItem
from orders.models import Order, OrderItem, OrderStatus

pytestmark = pytest.mark.django_db


@contextmanager
def rejected(constraint_name):
    """The statement inside must fail with this named database constraint."""
    with pytest.raises(IntegrityError, match=constraint_name), transaction.atomic():
        yield


@pytest.fixture
def order(table, staff_member):
    return Order.objects.create(table=table, created_by=staff_member)


# --- Order --------------------------------------------------------------------


def test_order_defaults(order):
    assert order.status == OrderStatus.PLACED
    assert order.paid_at is None
    assert order.created_at is not None and order.updated_at is not None


def test_db_rejects_unknown_order_status(table):
    with rejected("order_status_valid"):
        Order.objects.create(table=table, status="ready")


def test_updated_at_changes_on_save(order):
    before = order.updated_at
    order.status = OrderStatus.PREPARING
    order.save()
    order.refresh_from_db()
    assert order.updated_at > before


def test_table_with_orders_cannot_be_deleted(table, order):
    with pytest.raises(ProtectedError):
        table.delete()


def test_deleting_the_creator_keeps_the_order(order, staff_member):
    staff_member.delete()
    order.refresh_from_db()
    assert order.created_by is None


def test_order_without_creator_is_allowed(table):
    assert Order.objects.create(table=table).created_by is None


# --- OrderItem ----------------------------------------------------------------


def test_unit_price_is_copied_from_the_menu_item(order, menu_item):
    line = OrderItem.objects.create(order=order, menu_item=menu_item, quantity=2)
    assert line.unit_price == Decimal("3500.00")
    assert line.line_total == Decimal("7000.00")


def test_later_price_change_does_not_change_the_order(order, menu_item):
    line = OrderItem.objects.create(order=order, menu_item=menu_item, quantity=1)
    menu_item.price = Decimal("4000.00")
    menu_item.save()
    line.refresh_from_db()
    assert line.unit_price == Decimal("3500.00")


def test_an_explicit_unit_price_is_kept(order, menu_item):
    line = OrderItem.objects.create(
        order=order, menu_item=menu_item, quantity=1, unit_price=Decimal("3000.00")
    )
    assert line.unit_price == Decimal("3000.00")


def test_order_total(order, menu_item, category):
    chapman = MenuItem.objects.create(category=category, name="Chapman", price=Decimal("1500"))
    OrderItem.objects.create(order=order, menu_item=menu_item, quantity=2)
    OrderItem.objects.create(order=order, menu_item=chapman, quantity=3)
    assert order.total == Decimal("11500.00")


def test_db_rejects_same_dish_twice_on_an_order(order, menu_item):
    OrderItem.objects.create(order=order, menu_item=menu_item, quantity=1)
    with rejected("orderitem_unique_menu_item_per_order"):
        OrderItem.objects.create(order=order, menu_item=menu_item, quantity=2)


def test_same_dish_on_two_orders_is_allowed(order, table, menu_item):
    second = Order.objects.create(table=table)
    OrderItem.objects.create(order=order, menu_item=menu_item, quantity=1)
    assert OrderItem.objects.create(order=second, menu_item=menu_item, quantity=1).pk


def test_db_rejects_quantity_zero(order, menu_item):
    with rejected("orderitem_quantity_positive"):
        OrderItem.objects.create(order=order, menu_item=menu_item, quantity=0)


def test_db_rejects_negative_quantity(order, menu_item):
    # PositiveSmallIntegerField adds its own ">= 0" check, which fires too.
    with pytest.raises(IntegrityError), transaction.atomic():
        OrderItem.objects.create(order=order, menu_item=menu_item, quantity=-1)


def test_ordered_dish_cannot_be_deleted(order, menu_item):
    OrderItem.objects.create(order=order, menu_item=menu_item, quantity=1)
    with pytest.raises(ProtectedError):
        menu_item.delete()


def test_deleting_an_order_deletes_its_items(order, menu_item):
    OrderItem.objects.create(order=order, menu_item=menu_item, quantity=1)
    order.delete()
    assert not OrderItem.objects.exists()
