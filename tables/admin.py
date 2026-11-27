from django.contrib import admin

from .models import Reservation, Table


@admin.register(Table)
class TableAdmin(admin.ModelAdmin):
    list_display = ("number", "seats", "is_active")
    list_filter = ("is_active", "seats")
    search_fields = ("number",)


@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):
    list_display = ("table", "customer", "party_size", "starts_at", "ends_at", "status")
    list_filter = ("status", "table", "starts_at")
    search_fields = ("customer__username", "customer__email", "note")
    list_select_related = ("table", "customer")
    autocomplete_fields = ("customer",)
    date_hierarchy = "starts_at"
    readonly_fields = ("created_at",)
