"""Which status moves an order may make, and the one function that makes them.

Like Task 4's applications/workflow.py: every status change goes through
move(), which locks the order row, re-reads its status under the lock, and
writes the new status and its history row in one transaction. Cancelling
also gives back the stock in that same transaction.

Lock order: the order row first, then its ingredients in id order (the same
order place_order() and restocking use), so these can't deadlock.
"""

from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.http import Http404
from django.utils import timezone

from config.exceptions import InvalidMove
from menu.models import Ingredient, StockMovement, StockReason
from menu.stock import lock_ingredients

from .models import Order, OrderStatus, OrderStatusChange

S = OrderStatus

MOVES = {
    S.PLACED: (S.PREPARING, S.CANCELLED),
    S.PREPARING: (S.SERVED,),
    S.SERVED: (S.PAID,),
}


def allowed_moves(status):
    return [str(s) for s in MOVES.get(status, ())]


def move(order_id, to_status, *, by, note=""):
    """Move one order to to_status if MOVES allows it from its status now."""
    with transaction.atomic():
        order = Order.objects.select_for_update().filter(pk=order_id).first()
        if order is None:
            raise Http404("Order not found.")
        current = order.status
        allowed = allowed_moves(current)
        if to_status not in allowed:
            raise InvalidMove("order", current, to_status, allowed)

        if to_status == S.CANCELLED:
            _give_back_stock(order, by)
        if to_status == S.PAID:
            order.paid_at = timezone.now()
        order.status = to_status
        order.save(update_fields=["status", "paid_at", "updated_at"])
        OrderStatusChange.objects.create(
            order=order, from_status=current, to_status=to_status, changed_by=by, note=note
        )
    return order


def _give_back_stock(order, by):
    """Return exactly what this order took (from its movements, not today's recipes)."""
    taken = defaultdict(Decimal)
    for ingredient_id, change in order.stock_movements.values_list("ingredient_id", "change"):
        taken[ingredient_id] -= change  # order rows are negative, give-backs positive
    taken = {pk: amount for pk, amount in taken.items() if amount > 0}
    if not taken:
        return
    stock = lock_ingredients(taken)
    for pk, amount in taken.items():
        stock[pk].stock_quantity += amount
    Ingredient.objects.bulk_update(stock.values(), ["stock_quantity"])
    StockMovement.objects.bulk_create(
        StockMovement(
            ingredient_id=pk,
            change=amount,
            reason=StockReason.ORDER_CANCELLED,
            order=order,
            created_by=by,
        )
        for pk, amount in sorted(taken.items())
    )
