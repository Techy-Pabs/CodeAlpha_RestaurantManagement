"""The numbers behind the reports. Each function runs a fixed number of queries.

A day is a restaurant day (settings.TIME_ZONE, Africa/Lagos), not a UTC day:
an order paid at 00:30 in Lagos is 23:30 UTC the evening before, and it
counts for the Lagos date. Sales count only paid orders, by when they were
paid, at the price each item was ordered at.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Count, DecimalField, ExpressionWrapper, F, Sum, Value
from django.db.models.functions import Coalesce, TruncDate

from menu.models import Ingredient, RecipeItem
from orders.models import Order, OrderItem, OrderStatus
from tables.booking import restaurant_tz

ZERO = Decimal("0.00")
KOBO = Decimal("0.01")

LINE_TOTAL = ExpressionWrapper(
    F("quantity") * F("unit_price"), output_field=DecimalField(max_digits=14, decimal_places=2)
)


def day_bounds(first, last):
    """[start of `first`, start of the day after `last`) as aware Lagos datetimes."""
    tz = restaurant_tz()
    start = datetime.combine(first, datetime.min.time(), tzinfo=tz)
    end = datetime.combine(last + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    return start, end


def average(revenue, orders):
    if not orders:
        return ZERO
    return (revenue / orders).quantize(KOBO, rounding=ROUND_HALF_UP)


def sales(first, last):
    """Paid orders, revenue and average order value per Lagos day. One query."""
    start, end = day_bounds(first, last)
    rows = (
        Order.objects.filter(status=OrderStatus.PAID, paid_at__gte=start, paid_at__lt=end)
        .annotate(day=TruncDate("paid_at", tzinfo=restaurant_tz()))
        .values("day")
        .annotate(
            # One row per order item after the join, so count orders once each.
            orders=Count("pk", distinct=True),
            revenue=Coalesce(
                Sum(F("items__quantity") * F("items__unit_price")),
                Value(ZERO),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
        )
        .order_by("day")
    )
    by_day = {row["day"]: row for row in rows}

    days = []
    total_orders, total_revenue = 0, ZERO
    day = first
    while day <= last:
        row = by_day.get(day, {"orders": 0, "revenue": ZERO})
        orders, revenue = row["orders"], row["revenue"]
        days.append(
            {
                "date": day,
                "paid_orders": orders,
                "revenue": revenue,
                "average_order_value": average(revenue, orders),
            }
        )
        total_orders += orders
        total_revenue += revenue
        day += timedelta(days=1)

    return {
        "from": first,
        "to": last,
        "days": days,
        "totals": {
            "paid_orders": total_orders,
            "revenue": total_revenue,
            "average_order_value": average(total_revenue, total_orders),
        },
    }


ORDERINGS = {
    "quantity": ("-quantity_sold", "-revenue", "menu_item__name"),
    "revenue": ("-revenue", "-quantity_sold", "menu_item__name"),
}


def top_items(first, last, limit, by="quantity"):
    """Best-selling dishes from orders paid in the range. One query."""
    start, end = day_bounds(first, last)
    rows = (
        OrderItem.objects.filter(
            order__status=OrderStatus.PAID, order__paid_at__gte=start, order__paid_at__lt=end
        )
        .values("menu_item_id", "menu_item__name", "menu_item__category__name")
        .annotate(
            quantity_sold=Sum("quantity"),
            revenue=Sum(LINE_TOTAL),
            orders=Count("order_id", distinct=True),
        )
        .order_by(*ORDERINGS[by])[:limit]
    )
    items = [
        {
            "menu_item_id": row["menu_item_id"],
            "name": row["menu_item__name"],
            "category": row["menu_item__category__name"],
            "quantity_sold": row["quantity_sold"],
            "revenue": row["revenue"],
            "orders": row["orders"],
        }
        for row in rows
    ]
    return {"from": first, "to": last, "by": by, "limit": limit, "items": items}


def stock_alerts():
    """Ingredients running low, and dishes on the menu that can't be made. Two queries.

    A dish is unavailable when one portion needs more of some ingredient than
    is in stock: the same rule as is_available on the public menu.
    """
    low = list(Ingredient.objects.filter(stock_quantity__lte=F("low_stock_threshold")))

    short_lines = (
        RecipeItem.objects.filter(
            menu_item__is_active=True,
            menu_item__category__is_active=True,
            quantity__gt=F("ingredient__stock_quantity"),
        )
        .select_related("menu_item__category", "ingredient")
        .order_by("menu_item__name", "ingredient__name")
    )
    dishes = {}
    short = defaultdict(list)
    for line in short_lines:
        dishes.setdefault(line.menu_item_id, line.menu_item)
        short[line.menu_item_id].append(
            {
                "ingredient_id": line.ingredient_id,
                "ingredient": line.ingredient.name,
                "unit": line.ingredient.unit,
                "needed_per_portion": line.quantity,
                "available": line.ingredient.stock_quantity,
            }
        )
    unavailable = [
        {
            "menu_item_id": pk,
            "name": dish.name,
            "category": dish.category.name,
            "short_ingredients": short[pk],
        }
        for pk, dish in dishes.items()
    ]
    return {"low_stock_ingredients": low, "unavailable_menu_items": unavailable}
