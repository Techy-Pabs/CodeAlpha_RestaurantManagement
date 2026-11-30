"""Shared admin helpers."""


class ReadOnlyAdminMixin:
    """No add, change or delete in the admin; rows can still be viewed.

    For data that only the API's ledgered paths may write (order items, stock
    movements), so the admin can't change stock without a matching record.
    Works on ModelAdmin and on inlines.
    """

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
