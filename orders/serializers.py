from rest_framework import serializers

from menu.models import MenuItem
from menu.serializers import UserRefSerializer
from tables.models import Table

from .models import Order, OrderItem, OrderStatus, OrderStatusChange
from .workflow import allowed_moves

MAX_PER_DISH = 100
MAX_LINES = 50


class TableRefSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    number = serializers.IntegerField()


# --- placing an order ---------------------------------------------------------


class OrderLineInSerializer(serializers.Serializer):
    menu_item_id = serializers.IntegerField(min_value=1)
    quantity = serializers.IntegerField(min_value=1, max_value=MAX_PER_DISH)


class OrderCreateSerializer(serializers.Serializer):
    table_id = serializers.IntegerField(min_value=1)
    items = OrderLineInSerializer(
        many=True,
        allow_empty=False,
        max_length=MAX_LINES,
        help_text="The same dish twice is merged into one line.",
    )

    def validate_table_id(self, value):
        table = Table.objects.filter(pk=value, is_active=True).first()
        if table is None:
            raise serializers.ValidationError("No active table with that id.")
        self._table = table
        return value

    def validate_items(self, value):
        merged = {}
        for line in value:
            merged[line["menu_item_id"]] = merged.get(line["menu_item_id"], 0) + line["quantity"]
        too_many = sorted(pk for pk, quantity in merged.items() if quantity > MAX_PER_DISH)
        if too_many:
            raise serializers.ValidationError(
                f"At most {MAX_PER_DISH} of one dish per order (dish {too_many[0]})."
            )
        # An active dish in an active category: what the public menu shows.
        dishes = MenuItem.objects.filter(
            pk__in=merged, is_active=True, category__is_active=True
        ).in_bulk()
        missing = sorted(pk for pk in merged if pk not in dishes)
        if missing:
            raise serializers.ValidationError(
                f"Not on the menu: {', '.join(str(pk) for pk in missing)}."
            )
        return [(dishes[pk], quantity) for pk, quantity in merged.items()]

    def validate(self, attrs):
        attrs["table"] = self._table
        return attrs


class ShortageSerializer(serializers.Serializer):
    ingredient_id = serializers.IntegerField(source="ingredient.id")
    ingredient = serializers.CharField(source="ingredient.name")
    unit = serializers.CharField(source="ingredient.unit")
    needed = serializers.DecimalField(max_digits=15, decimal_places=3)
    available = serializers.DecimalField(max_digits=12, decimal_places=3)


class NotEnoughStockSerializer(serializers.Serializer):
    detail = serializers.CharField()
    shortages = ShortageSerializer(many=True)


# --- reading orders -----------------------------------------------------------


class OrderItemSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="menu_item.name", read_only=True)
    line_total = serializers.DecimalField(max_digits=12, decimal_places=2, read_only=True)

    class Meta:
        model = OrderItem
        fields = ["id", "menu_item", "name", "quantity", "unit_price", "line_total"]
        read_only_fields = fields


class StatusChangeSerializer(serializers.ModelSerializer):
    changed_by = UserRefSerializer(read_only=True, allow_null=True)

    class Meta:
        model = OrderStatusChange
        fields = ["from_status", "to_status", "changed_by", "note", "created_at"]
        read_only_fields = fields


class OrderSerializer(serializers.ModelSerializer):
    table = TableRefSerializer(read_only=True)
    created_by = UserRefSerializer(read_only=True, allow_null=True)
    items = OrderItemSerializer(many=True, read_only=True)
    total = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    allowed_moves = serializers.SerializerMethodField()
    status_history = StatusChangeSerializer(source="status_changes", many=True, read_only=True)

    class Meta:
        model = Order
        fields = [
            "id",
            "table",
            "status",
            "allowed_moves",
            "created_by",
            "created_at",
            "updated_at",
            "paid_at",
            "items",
            "total",
            "status_history",
        ]
        read_only_fields = fields

    def get_allowed_moves(self, order) -> list[str]:
        return allowed_moves(order.status)


class OrderListQuerySerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=OrderStatus.choices, required=False)
    date = serializers.DateField(
        input_formats=["%Y-%m-%d"], required=False, help_text="Lagos date the order was placed."
    )


class OrderStatusInSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=OrderStatus.choices)
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
