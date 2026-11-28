"""Changing stock. Every change locks the ingredient row and writes a movement.

Locking order (to avoid deadlocks): an order row first if there is one, then
ingredient rows in id order. Restocking only ever locks one ingredient.
"""

from decimal import Decimal

from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.http import Http404

from config.exceptions import BadRequest

from .models import Ingredient, RecipeItem, StockMovement, StockReason

# Largest value Ingredient.stock_quantity (12 digits, 3 decimals) can hold.
MAX_STOCK = Decimal("999999999.999")


def too_much_stock_message():
    return f"Stock can't go above {MAX_STOCK:,}."


def lock_ingredients(ids):
    """{id: Ingredient} with each row locked FOR UPDATE, taken in id order."""
    rows = Ingredient.objects.select_for_update().filter(pk__in=ids).order_by("pk")
    return {ingredient.pk: ingredient for ingredient in rows}


def restock(ingredient_id, quantity, *, by, note=""):
    """Add `quantity` to one ingredient and record why, atomically."""
    with transaction.atomic():
        ingredient = lock_ingredients([ingredient_id]).get(ingredient_id)
        if ingredient is None:
            raise Http404("Ingredient not found.")
        new_stock = ingredient.stock_quantity + quantity
        if new_stock > MAX_STOCK:
            raise BadRequest(too_much_stock_message())
        ingredient.stock_quantity = new_stock
        ingredient.save(update_fields=["stock_quantity"])
        StockMovement.objects.create(
            ingredient=ingredient,
            change=quantity,
            reason=StockReason.RESTOCK,
            created_by=by,
            note=note,
        )
    return ingredient


def available_expression():
    """Annotation for a MenuItem queryset: True when every ingredient covers one portion."""
    short = RecipeItem.objects.filter(
        menu_item=OuterRef("pk"), quantity__gt=F("ingredient__stock_quantity")
    )
    return ~Exists(short)
