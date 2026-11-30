from django.contrib import admin

from config.admin_utils import ReadOnlyAdminMixin

from .models import Order, OrderItem, OrderStatusChange


class OrderItemInline(ReadOnlyAdminMixin, admin.TabularInline):
    """Read-only: items are written by placing an order, which also takes the stock."""

    model = OrderItem
    extra = 0
    fields = ("menu_item", "quantity", "unit_price", "line_total")
    readonly_fields = fields

    @admin.display(description="Line total (NGN)")
    def line_total(self, obj):
        return obj.line_total


class OrderStatusChangeInline(ReadOnlyAdminMixin, admin.TabularInline):
    """Read-only: the history is written by the API's status endpoint."""

    model = OrderStatusChange
    extra = 0
    fields = ("from_status", "to_status", "changed_by", "note", "created_at")
    readonly_fields = fields


@admin.register(Order)
class OrderAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    """View only. Orders are placed and moved through the API, so stock is
    taken when an order is placed and given back when it is cancelled."""

    list_display = ("id", "table", "status", "created_by", "created_at", "paid_at", "total")
    list_filter = ("status", "table", "created_at")
    search_fields = ("id", "created_by__username", "items__menu_item__name")
    list_select_related = ("table", "created_by")
    date_hierarchy = "created_at"
    fields = ("table", "status", "created_by", "created_at", "updated_at", "paid_at", "total")
    readonly_fields = fields
    inlines = [OrderItemInline, OrderStatusChangeInline]

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("items")

    @admin.display(description="Total (NGN)")
    def total(self, obj):
        return obj.total


@admin.register(OrderItem)
class OrderItemAdmin(ReadOnlyAdminMixin, admin.ModelAdmin):
    """Read-only: changing an item here would not change the stock it took."""

    list_display = ("order", "menu_item", "quantity", "unit_price")
    list_filter = ("order__status",)
    search_fields = ("menu_item__name",)
    list_select_related = ("order__table", "menu_item")
