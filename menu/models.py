from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

ZERO = Decimal("0")
# Smallest positive amount for 2- and 3-decimal fields (used by form validators).
KOBO = Decimal("0.01")
SMALLEST_QUANTITY = Decimal("0.001")


class MenuCategory(models.Model):
    name = models.CharField(max_length=100, unique=True)
    # Display order on the menu: lower comes first.
    position = models.PositiveSmallIntegerField(default=0)
    # Inactive categories (and everything in them) are hidden from the menu.
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["position", "name"]
        verbose_name_plural = "menu categories"

    def __str__(self):
        return self.name


class MenuItem(models.Model):
    # PROTECT: empty a category (or move its items) before deleting it.
    category = models.ForeignKey(MenuCategory, on_delete=models.PROTECT, related_name="items")
    name = models.CharField(max_length=150, unique=True)
    description = models.TextField(blank=True)
    # Naira (NGN), two decimal places (kobo).
    price = models.DecimalField(
        max_digits=10, decimal_places=2, validators=[MinValueValidator(KOBO)]
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["category__position", "name"]
        constraints = [
            models.CheckConstraint(
                condition=Q(price__gt=ZERO),
                name="menuitem_price_positive",
                violation_error_message="The price must be more than ₦0.",
            ),
        ]

    def __str__(self):
        return self.name


class Unit(models.TextChoices):
    GRAM = "g", "Grams"
    MILLILITRE = "ml", "Millilitres"
    PIECE = "pcs", "Pieces"


class Ingredient(models.Model):
    name = models.CharField(max_length=100, unique=True)
    unit = models.CharField(max_length=3, choices=Unit.choices)
    stock_quantity = models.DecimalField(
        max_digits=12, decimal_places=3, default=ZERO, validators=[MinValueValidator(ZERO)]
    )
    # Stock at or below this amount counts as running low.
    low_stock_threshold = models.DecimalField(
        max_digits=12, decimal_places=3, default=ZERO, validators=[MinValueValidator(ZERO)]
    )

    class Meta:
        ordering = ["name"]
        constraints = [
            models.CheckConstraint(
                condition=Q(stock_quantity__gte=ZERO),
                name="ingredient_stock_not_negative",
                violation_error_message="Stock can't go below zero.",
            ),
            models.CheckConstraint(
                condition=Q(low_stock_threshold__gte=ZERO),
                name="ingredient_threshold_not_negative",
            ),
            models.CheckConstraint(condition=Q(unit__in=Unit.values), name="ingredient_unit_valid"),
        ]

    def __str__(self):
        return f"{self.name} ({self.unit})"

    @property
    def is_low_on_stock(self):
        return self.stock_quantity <= self.low_stock_threshold


class RecipeItem(models.Model):
    """How much of one ingredient one portion of a menu item uses."""

    menu_item = models.ForeignKey(MenuItem, on_delete=models.CASCADE, related_name="recipe_items")
    # PROTECT: an ingredient used in a recipe can't be deleted.
    ingredient = models.ForeignKey(
        Ingredient, on_delete=models.PROTECT, related_name="recipe_items"
    )
    # In the ingredient's unit, per portion.
    quantity = models.DecimalField(
        max_digits=10, decimal_places=3, validators=[MinValueValidator(SMALLEST_QUANTITY)]
    )

    class Meta:
        ordering = ["menu_item", "ingredient__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["menu_item", "ingredient"],
                name="recipeitem_unique_ingredient_per_item",
                violation_error_message="This ingredient is already in the recipe.",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gt=ZERO), name="recipeitem_quantity_positive"
            ),
        ]

    def __str__(self):
        return f"{self.quantity} {self.ingredient.unit} {self.ingredient.name}"


class StockReason(models.TextChoices):
    ORDER = "order", "Order"
    ORDER_CANCELLED = "order_cancelled", "Order cancelled"
    RESTOCK = "restock", "Restock"
    ADJUSTMENT = "adjustment", "Adjustment"


ORDER_REASONS = [StockReason.ORDER, StockReason.ORDER_CANCELLED]


class StockMovement(models.Model):
    """One change to an ingredient's stock, and why. Never edited or deleted.

    Every change to Ingredient.stock_quantity writes one of these in the same
    transaction, so the movements of an ingredient add up to its stock.
    """

    # PROTECT: an ingredient with stock history can't be deleted.
    ingredient = models.ForeignKey(Ingredient, on_delete=models.PROTECT, related_name="movements")
    # Positive adds stock, negative takes it away (in the ingredient's unit).
    change = models.DecimalField(max_digits=12, decimal_places=3)
    reason = models.CharField(max_length=20, choices=StockReason.choices)
    # The order that used (or gave back) the stock. PROTECT: an order with
    # stock history can't be deleted.
    order = models.ForeignKey(
        "orders.Order",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="stock_movements",
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="stock_movements",
    )
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["ingredient", "-created_at"])]
        constraints = [
            models.CheckConstraint(condition=~Q(change=ZERO), name="stockmovement_change_not_zero"),
            models.CheckConstraint(
                condition=Q(reason__in=StockReason.values), name="stockmovement_reason_valid"
            ),
            # Order movements point at their order; restocks and adjustments don't.
            models.CheckConstraint(
                condition=Q(reason__in=ORDER_REASONS, order__isnull=False)
                | (~Q(reason__in=ORDER_REASONS) & Q(order__isnull=True)),
                name="stockmovement_order_matches_reason",
            ),
            # An order takes stock; a cancellation or a restock gives it back.
            models.CheckConstraint(
                condition=Q(reason=StockReason.ORDER, change__lt=ZERO)
                | Q(reason__in=[StockReason.ORDER_CANCELLED, StockReason.RESTOCK], change__gt=ZERO)
                | Q(reason=StockReason.ADJUSTMENT),
                name="stockmovement_sign_matches_reason",
            ),
        ]

    def __str__(self):
        sign = "+" if self.change > 0 else ""
        return f"{sign}{self.change} {self.ingredient.unit} {self.ingredient.name} ({self.reason})"
