from django.contrib import admin

from .models import Ingredient, MenuCategory, MenuItem, RecipeItem, StockMovement


@admin.register(MenuCategory)
class MenuCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "position", "is_active")
    list_editable = ("position", "is_active")
    search_fields = ("name",)


class RecipeItemInline(admin.TabularInline):
    model = RecipeItem
    extra = 1
    autocomplete_fields = ("ingredient",)


@admin.register(MenuItem)
class MenuItemAdmin(admin.ModelAdmin):
    list_display = ("name", "category", "price", "is_active")
    list_filter = ("is_active", "category")
    search_fields = ("name", "description")
    list_select_related = ("category",)
    inlines = [RecipeItemInline]


@admin.register(Ingredient)
class IngredientAdmin(admin.ModelAdmin):
    list_display = ("name", "unit", "stock_quantity", "low_stock_threshold", "low_on_stock")
    list_filter = ("unit",)
    search_fields = ("name",)

    @admin.display(boolean=True, description="Low on stock")
    def low_on_stock(self, obj):
        return obj.is_low_on_stock


@admin.register(RecipeItem)
class RecipeItemAdmin(admin.ModelAdmin):
    list_display = ("menu_item", "ingredient", "quantity")
    list_filter = ("menu_item__category",)
    search_fields = ("menu_item__name", "ingredient__name")
    list_select_related = ("menu_item", "ingredient")


@admin.register(StockMovement)
class StockMovementAdmin(admin.ModelAdmin):
    """Read-only: stock history is written by the API, never edited by hand."""

    list_display = ("created_at", "ingredient", "change", "reason", "order", "created_by")
    list_filter = ("reason", "ingredient")
    search_fields = ("ingredient__name", "note")
    list_select_related = ("ingredient", "order", "created_by")
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
