"""Placing an order: check every ingredient, then take the stock, all or nothing."""

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from django.db import transaction

from menu.models import Ingredient, RecipeItem, StockMovement, StockReason
from menu.stock import lock_ingredients

from .models import Order, OrderItem, OrderStatus, OrderStatusChange


@dataclass(frozen=True)
class Shortage:
    ingredient: Ingredient
    needed: Decimal
    available: Decimal


class NotEnoughStock(Exception):
    """Raised inside the transaction so it rolls back; the view turns it into a 409."""

    def __init__(self, shortages):
        super().__init__("Not enough stock for this order.")
        self.shortages = shortages


def needed_per_ingredient(lines):
    """{ingredient_id: total needed} for [(menu_item, quantity)], from the recipes now."""
    portions = {menu_item.pk: quantity for menu_item, quantity in lines}
    needs = defaultdict(Decimal)
    recipe = RecipeItem.objects.filter(menu_item_id__in=portions).values_list(
        "menu_item_id", "ingredient_id", "quantity"
    )
    for menu_item_id, ingredient_id, per_portion in recipe:
        needs[ingredient_id] += per_portion * portions[menu_item_id]
    return dict(needs)


def place_order(*, table, lines, by):
    """Create an order for [(menu_item, quantity)] (merged, active) and take its stock.

    In one transaction: lock every ingredient the order needs (in id order,
    so two orders can't deadlock), check them all, and only then write the
    order, its items, the new stock levels and one movement per ingredient.
    If anything is short, NotEnoughStock is raised and nothing is written.
    """
    with transaction.atomic():
        needs = needed_per_ingredient(lines)
        stock = lock_ingredients(needs)
        shortages = [
            Shortage(stock[pk], needed, stock[pk].stock_quantity)
            for pk, needed in sorted(needs.items())
            if stock[pk].stock_quantity < needed
        ]
        if shortages:
            raise NotEnoughStock(shortages)

        order = Order.objects.create(table=table, created_by=by)
        OrderItem.objects.bulk_create(
            OrderItem(order=order, menu_item=item, quantity=quantity, unit_price=item.price)
            for item, quantity in lines
        )
        for pk, needed in needs.items():
            stock[pk].stock_quantity -= needed
        Ingredient.objects.bulk_update(stock.values(), ["stock_quantity"])
        StockMovement.objects.bulk_create(
            StockMovement(
                ingredient_id=pk,
                change=-needed,
                reason=StockReason.ORDER,
                order=order,
                created_by=by,
            )
            for pk, needed in sorted(needs.items())
        )
        OrderStatusChange.objects.create(
            order=order, from_status="", to_status=OrderStatus.PLACED, changed_by=by
        )
    return order
