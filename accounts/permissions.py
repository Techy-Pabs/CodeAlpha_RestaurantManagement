from rest_framework.permissions import BasePermission


def _logged_in(request):
    return bool(request.user and request.user.is_authenticated)


class IsCustomer(BasePermission):
    """Logged in with the customer role (only customers book tables)."""

    message = "Only customers can do this."

    def has_permission(self, request, view):
        return _logged_in(request) and request.user.is_customer


class IsStaffOrManager(BasePermission):
    """Logged in as restaurant staff or a manager (the role, not is_staff)."""

    message = "Only staff and managers can do this."

    def has_permission(self, request, view):
        return _logged_in(request) and (request.user.is_staff_member or request.user.is_manager)


class IsManager(BasePermission):
    """Logged in with the manager role."""

    message = "Only managers can do this."

    def has_permission(self, request, view):
        return _logged_in(request) and request.user.is_manager
