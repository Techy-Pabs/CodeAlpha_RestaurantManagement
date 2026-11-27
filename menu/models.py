from decimal import Decimal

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
