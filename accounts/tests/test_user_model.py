import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from rest_framework.test import APIRequestFactory

from accounts.models import Role, User
from accounts.permissions import IsManager, IsStaffOrManager

pytestmark = pytest.mark.django_db

PASSWORD = "pw-12345!"


def test_custom_user_model_is_active():
    assert get_user_model() is User


def test_role_is_text_choices():
    assert Role.values == ["customer", "staff", "manager"]


def test_new_user_defaults_to_customer():
    user = User.objects.create_user(username="alice", password=PASSWORD)
    assert user.role == Role.CUSTOMER
    assert user.is_customer and not user.is_staff_member and not user.is_manager


@pytest.mark.parametrize("role", Role.values)
def test_user_with_each_role_is_saved(role):
    user = User.objects.create_user(username="alice", password=PASSWORD, role=role)
    user.refresh_from_db()
    assert user.role == role


@pytest.mark.parametrize("role", ["", "admin", "Manager", "waiter"])
def test_db_rejects_invalid_role(role):
    with pytest.raises(IntegrityError, match="user_role_valid"), transaction.atomic():
        User.objects.create_user(username="alice", password=PASSWORD, role=role)


def test_model_validation_explains_invalid_role():
    """The admin form runs this check, so it shows a clear error, not a 500."""
    with pytest.raises(ValidationError, match="Choose a role"):
        User(username="alice", role="chef").validate_constraints()


def test_superuser_is_a_manager_by_default():
    admin = User.objects.create_superuser("root", "root@example.com", PASSWORD)
    assert admin.role == Role.MANAGER
    assert admin.is_staff and admin.is_superuser


def test_role_staff_does_not_grant_admin_access():
    """The staff role is a restaurant job; is_staff (admin login) stays separate."""
    waiter = User.objects.create_user(username="tunde", password=PASSWORD, role=Role.STAFF)
    assert waiter.is_staff_member
    assert not waiter.is_staff


# --- permission classes -------------------------------------------------------


def _request_as(user):
    request = APIRequestFactory().get("/")
    request.user = user
    return request


@pytest.mark.parametrize(
    ("role", "staff_or_manager", "manager_only"),
    [
        (Role.CUSTOMER, False, False),
        (Role.STAFF, True, False),
        (Role.MANAGER, True, True),
    ],
)
def test_permissions_follow_the_role(role, staff_or_manager, manager_only):
    user = User.objects.create_user(username=f"u-{role}", password=PASSWORD, role=role)
    request = _request_as(user)
    assert IsStaffOrManager().has_permission(request, None) is staff_or_manager
    assert IsManager().has_permission(request, None) is manager_only


def test_permissions_refuse_anonymous_users():
    request = _request_as(AnonymousUser())
    assert IsStaffOrManager().has_permission(request, None) is False
    assert IsManager().has_permission(request, None) is False
