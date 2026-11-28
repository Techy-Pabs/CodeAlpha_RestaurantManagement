from decimal import Decimal

from django.db import transaction
from rest_framework import serializers

from .models import (
    SMALLEST_QUANTITY,
    Ingredient,
    MenuCategory,
    MenuItem,
    RecipeItem,
    StockMovement,
    StockReason,
)
from .stock import MAX_STOCK

FIXED_AFTER_CREATE = (
    "{field} can't be changed here. Stock changes go through "
    "POST /api/ingredients/{{id}}/restock/ so every change is recorded."
)
UNIT_FIXED = (
    "The unit can't be changed: recipes and stock are measured in it. "
    "Create a new ingredient instead."
)


# --- public menu --------------------------------------------------------------


class PublicMenuItemSerializer(serializers.ModelSerializer):
    is_available = serializers.BooleanField(
        read_only=True, help_text="True when there is enough stock for one portion."
    )

    class Meta:
        model = MenuItem
        fields = ["id", "name", "description", "price", "is_available"]
        read_only_fields = fields


class PublicCategorySerializer(serializers.ModelSerializer):
    items = PublicMenuItemSerializer(many=True, read_only=True)

    class Meta:
        model = MenuCategory
        fields = ["id", "name", "position", "items"]
        read_only_fields = fields


# --- managing the menu --------------------------------------------------------


class CategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = MenuCategory
        fields = ["id", "name", "position", "is_active"]


class RecipeLineSerializer(serializers.ModelSerializer):
    """One ingredient of a dish, as shown inside the dish."""

    ingredient_name = serializers.CharField(source="ingredient.name", read_only=True)
    unit = serializers.CharField(source="ingredient.unit", read_only=True)

    class Meta:
        model = RecipeItem
        fields = ["id", "ingredient", "ingredient_name", "unit", "quantity"]
        read_only_fields = fields


class MenuItemSerializer(serializers.ModelSerializer):
    recipe = RecipeLineSerializer(source="recipe_items", many=True, read_only=True)
    is_available = serializers.BooleanField(
        read_only=True, help_text="True when there is enough stock for one portion."
    )

    class Meta:
        model = MenuItem
        fields = [
            "id",
            "category",
            "name",
            "description",
            "price",
            "is_active",
            "is_available",
            "recipe",
        ]


class RecipeItemSerializer(serializers.ModelSerializer):
    """A recipe line. Its dish and ingredient are fixed once created."""

    ingredient_name = serializers.CharField(source="ingredient.name", read_only=True)
    unit = serializers.CharField(source="ingredient.unit", read_only=True)

    class Meta:
        model = RecipeItem
        fields = ["id", "menu_item", "ingredient", "ingredient_name", "unit", "quantity"]

    def validate(self, attrs):
        if self.instance is not None:
            for field in ("menu_item", "ingredient"):
                sent = attrs.get(field)
                if sent is not None and sent != getattr(self.instance, field):
                    raise serializers.ValidationError(
                        {field: ["Fixed once created. Delete this line and add a new one."]}
                    )
        return attrs


# --- ingredients and stock ----------------------------------------------------


class IngredientSerializer(serializers.ModelSerializer):
    stock_quantity = serializers.DecimalField(
        max_digits=12,
        decimal_places=3,
        min_value=Decimal("0"),
        max_value=MAX_STOCK,
        required=False,
        help_text="Opening stock, only when creating (recorded as an adjustment). "
        "Afterwards use the restock endpoint.",
    )
    is_low_on_stock = serializers.BooleanField(read_only=True)

    class Meta:
        model = Ingredient
        fields = ["id", "name", "unit", "stock_quantity", "low_stock_threshold", "is_low_on_stock"]

    def validate(self, attrs):
        if self.instance is not None:
            if "stock_quantity" in self.initial_data:
                raise serializers.ValidationError(
                    {"stock_quantity": [FIXED_AFTER_CREATE.format(field="Stock")]}
                )
            if "unit" in attrs and attrs["unit"] != self.instance.unit:
                raise serializers.ValidationError({"unit": [UNIT_FIXED]})
        return attrs

    def create(self, validated_data):
        user = self.context["request"].user
        with transaction.atomic():
            ingredient = Ingredient.objects.create(**validated_data)
            if ingredient.stock_quantity > 0:
                StockMovement.objects.create(
                    ingredient=ingredient,
                    change=ingredient.stock_quantity,
                    reason=StockReason.ADJUSTMENT,
                    created_by=user,
                    note="Opening stock",
                )
        return ingredient


class RestockSerializer(serializers.Serializer):
    quantity = serializers.DecimalField(
        max_digits=12,
        decimal_places=3,
        min_value=SMALLEST_QUANTITY,
        help_text="How much arrived, in the ingredient's unit. More than 0.",
    )
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")


class UserRefSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    username = serializers.CharField()


class StockMovementSerializer(serializers.ModelSerializer):
    created_by = UserRefSerializer(read_only=True, allow_null=True)

    class Meta:
        model = StockMovement
        fields = ["id", "change", "reason", "order", "created_by", "note", "created_at"]
        read_only_fields = fields


class LowStockQuerySerializer(serializers.Serializer):
    low_stock = serializers.BooleanField(
        required=False,
        allow_null=True,
        default=None,
        help_text="true: only ingredients at or below their low-stock threshold; "
        "false: only those above it.",
    )
