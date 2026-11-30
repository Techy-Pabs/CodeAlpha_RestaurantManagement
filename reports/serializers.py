from datetime import timedelta

from django.utils import timezone
from rest_framework import serializers

from tables.booking import restaurant_tz

from .queries import ORDERINGS

MAX_DAYS = 92
MAX_LIMIT = 100


def money(**kwargs):
    return serializers.DecimalField(max_digits=14, decimal_places=2, **kwargs)


# --- query parameters ---------------------------------------------------------


class DateRangeQuerySerializer(serializers.Serializer):
    """?from=&to= as Lagos dates, both included.

    Both missing: today. Only `from`: from then until today. Only `to`: that
    one day. At most MAX_DAYS days.
    """

    to = serializers.DateField(
        input_formats=["%Y-%m-%d"], required=False, help_text="Last day (Lagos), included."
    )

    def get_fields(self):
        # "from" is a Python keyword, so it can't be a class attribute.
        fields = super().get_fields()
        fields["from"] = serializers.DateField(
            input_formats=["%Y-%m-%d"],
            required=False,
            help_text=f"First day (Lagos), included. Defaults to today. At most {MAX_DAYS} days.",
        )
        return {"from": fields.pop("from"), **fields}

    def validate(self, attrs):
        today = timezone.localtime(timezone.now(), restaurant_tz()).date()
        first, last = attrs.get("from"), attrs.get("to")
        if last is None:
            last = today
        if first is None:
            first = last
        if first > last:
            raise serializers.ValidationError({"from": ["Must be on or before `to`."]})
        if last - first >= timedelta(days=MAX_DAYS):
            raise serializers.ValidationError(
                {"to": [f"The range can be at most {MAX_DAYS} days."]}
            )
        attrs["from"], attrs["to"] = first, last
        return attrs


class TopItemsQuerySerializer(DateRangeQuerySerializer):
    limit = serializers.IntegerField(
        min_value=1, max_value=MAX_LIMIT, default=10, help_text="How many dishes (1-100)."
    )
    by = serializers.ChoiceField(
        choices=list(ORDERINGS),
        default="quantity",
        help_text="Rank by quantity sold (default) or by revenue.",
    )


# --- responses ----------------------------------------------------------------


class SalesDaySerializer(serializers.Serializer):
    date = serializers.DateField()
    paid_orders = serializers.IntegerField()
    revenue = money()
    average_order_value = money()


class SalesTotalsSerializer(serializers.Serializer):
    paid_orders = serializers.IntegerField()
    revenue = money()
    average_order_value = money()


class RangeSerializer(serializers.Serializer):
    to = serializers.DateField()

    def get_fields(self):
        fields = super().get_fields()
        return {"from": serializers.DateField(), **fields}


class SalesReportSerializer(RangeSerializer):
    days = SalesDaySerializer(many=True, help_text="Every day in the range, oldest first.")
    totals = SalesTotalsSerializer()


class TopItemSerializer(serializers.Serializer):
    menu_item_id = serializers.IntegerField()
    name = serializers.CharField()
    category = serializers.CharField()
    quantity_sold = serializers.IntegerField()
    revenue = money()
    orders = serializers.IntegerField(help_text="Paid orders that included this dish.")


class TopItemsReportSerializer(RangeSerializer):
    by = serializers.CharField()
    limit = serializers.IntegerField()
    items = TopItemSerializer(many=True)


class LowIngredientSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    name = serializers.CharField()
    unit = serializers.CharField()
    stock_quantity = serializers.DecimalField(max_digits=12, decimal_places=3)
    low_stock_threshold = serializers.DecimalField(max_digits=12, decimal_places=3)


class ShortIngredientSerializer(serializers.Serializer):
    ingredient_id = serializers.IntegerField()
    ingredient = serializers.CharField()
    unit = serializers.CharField()
    needed_per_portion = serializers.DecimalField(max_digits=10, decimal_places=3)
    available = serializers.DecimalField(max_digits=12, decimal_places=3)


class UnavailableItemSerializer(serializers.Serializer):
    menu_item_id = serializers.IntegerField()
    name = serializers.CharField()
    category = serializers.CharField()
    short_ingredients = ShortIngredientSerializer(many=True)


class StockAlertsSerializer(serializers.Serializer):
    low_stock_ingredients = LowIngredientSerializer(
        many=True, help_text="At or below their low-stock threshold, by name."
    )
    unavailable_menu_items = UnavailableItemSerializer(
        many=True, help_text="Dishes on the menu without enough stock for one portion."
    )
