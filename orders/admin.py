from django.contrib import admin

from .models import Order, OrderItem, OrderStatusChange


class OrderItemInline(admin.TabularInline):
    model = OrderItem
    extra = 1
    autocomplete_fields = ("menu_item",)


class OrderStatusChangeInline(admin.TabularInline):
    """Read-only: the history is written by the API's status endpoint."""

    model = OrderStatusChange
    extra = 0
    can_delete = False
    readonly_fields = ("from_status", "to_status", "changed_by", "note", "created_at")

    def has_add_permission(self, request, obj=None):
        return False


@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ("id", "table", "status", "created_by", "created_at", "paid_at")
    list_filter = ("status", "table", "created_at")
    search_fields = ("id", "created_by__username", "items__menu_item__name")
    list_select_related = ("table", "created_by")
    date_hierarchy = "created_at"
    readonly_fields = ("created_at", "updated_at")
    inlines = [OrderItemInline, OrderStatusChangeInline]


@admin.register(OrderItem)
class OrderItemAdmin(admin.ModelAdmin):
    list_display = ("order", "menu_item", "quantity", "unit_price")
    list_filter = ("order__status",)
    search_fields = ("menu_item__name",)
    list_select_related = ("order__table", "menu_item")
