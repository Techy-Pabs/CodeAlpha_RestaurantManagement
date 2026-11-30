"""Every admin page loads, so a typo in list_display or search_fields fails here."""

from datetime import timedelta
from decimal import Decimal

import pytest
from django.contrib import admin
from django.urls import reverse
from django.utils import timezone

from menu.models import Ingredient, RecipeItem, StockMovement, StockReason
from orders.models import Order, OrderItem
from tables.models import Reservation

pytestmark = pytest.mark.django_db

MODELS = sorted(admin.site._registry, key=lambda m: m._meta.label)
LOCAL_APPS = {"accounts", "tables", "menu", "orders"}
LOCAL_MODELS = [m for m in MODELS if m._meta.app_label in LOCAL_APPS]
# Admins that refuse adds on purpose: written only by the API's ledgered paths.
READ_ONLY_MODELS = [Order, OrderItem, StockMovement]
ADDABLE_MODELS = [m for m in LOCAL_MODELS if m not in READ_ONLY_MODELS]
PASSWORD = "Tr1cky-Horse-Battery"


@pytest.fixture
def admin_client_logged_in(client, django_user_model):
    root = django_user_model.objects.create_superuser("root", "root@example.com", "pw-12345!")
    client.force_login(root)
    return client


@pytest.fixture
def sample_data(customer, staff_member, table, menu_item, ingredient):
    """One of everything, so list pages render real rows."""
    starts = timezone.now() + timedelta(days=1)
    Reservation.objects.create(
        customer=customer,
        table=table,
        party_size=2,
        starts_at=starts,
        ends_at=starts + timedelta(hours=2),
    )
    RecipeItem.objects.create(menu_item=menu_item, ingredient=ingredient, quantity=Decimal("200"))
    order = Order.objects.create(table=table, created_by=staff_member)
    OrderItem.objects.create(order=order, menu_item=menu_item, quantity=2)
    StockMovement.objects.create(
        ingredient=ingredient, change=Decimal("-400"), reason=StockReason.ORDER, order=order
    )
    return order


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m._meta.label)
def test_changelist_and_search_load(admin_client_logged_in, model, sample_data):
    opts = model._meta
    url = reverse(f"admin:{opts.app_label}_{opts.model_name}_changelist")
    assert admin_client_logged_in.get(url).status_code == 200
    assert admin_client_logged_in.get(url, {"q": "jollof"}).status_code == 200
    assert admin_client_logged_in.get(url, {"q": "1"}).status_code == 200


@pytest.mark.parametrize("model", ADDABLE_MODELS, ids=lambda m: m._meta.label)
def test_add_page_loads(admin_client_logged_in, model):
    opts = model._meta
    url = reverse(f"admin:{opts.app_label}_{opts.model_name}_add")
    assert admin_client_logged_in.get(url).status_code == 200


def _admin_urls(model, pk):
    opts = model._meta
    prefix = f"admin:{opts.app_label}_{opts.model_name}"
    return (
        reverse(f"{prefix}_add"),
        reverse(f"{prefix}_change", args=[pk]),
        reverse(f"{prefix}_delete", args=[pk]),
    )


def _snapshot(model):
    return list(model.objects.order_by("pk").values())


@pytest.mark.parametrize("model", READ_ONLY_MODELS, ids=lambda m: m._meta.label)
def test_ledgered_data_is_read_only_in_admin(admin_client_logged_in, sample_data, model):
    obj = model.objects.first()
    add, change, delete = _admin_urls(model, obj.pk)
    before = _snapshot(model)

    assert admin_client_logged_in.get(add).status_code == 403
    assert admin_client_logged_in.post(add, {}).status_code == 403
    assert admin_client_logged_in.get(delete).status_code == 403
    assert admin_client_logged_in.post(delete, {"post": "yes"}).status_code == 403
    # The change page opens as a read-only view; posting to it is refused.
    view = admin_client_logged_in.get(change)
    assert view.status_code == 200
    assert b'name="_save"' not in view.content
    assert admin_client_logged_in.post(change, {"quantity": "99"}).status_code == 403

    assert _snapshot(model) == before


@pytest.mark.parametrize("model", READ_ONLY_MODELS, ids=lambda m: m._meta.label)
def test_bulk_delete_action_is_not_offered(admin_client_logged_in, sample_data, model):
    opts = model._meta
    url = reverse(f"admin:{opts.app_label}_{opts.model_name}_changelist")
    response = admin_client_logged_in.post(
        url,
        {"action": "delete_selected", "_selected_action": [o.pk for o in model.objects.all()]},
    )
    assert b"delete_selected" not in admin_client_logged_in.get(url).content
    assert response.status_code in (200, 302)
    assert model.objects.exists()


def test_order_page_shows_items_without_edit_fields(admin_client_logged_in, sample_data):
    response = admin_client_logged_in.get(
        reverse("admin:orders_order_change", args=[sample_data.pk])
    )
    assert response.status_code == 200
    content = response.content.decode()
    assert "Jollof Rice" in content
    assert "7000.00" in content  # line total and order total (2 x 3500)
    # No editable item rows and no empty "add another" row.
    assert 'name="items-0-quantity"' not in content
    assert 'name="items-__prefix__-menu_item"' not in content
    assert 'name="status"' not in content


def test_ingredient_stock_cannot_be_edited_in_admin(admin_client_logged_in, ingredient):
    url = reverse("admin:menu_ingredient_change", args=[ingredient.pk])
    page = admin_client_logged_in.get(url)
    assert page.status_code == 200
    assert b'name="stock_quantity"' not in page.content
    response = admin_client_logged_in.post(
        url,
        {"name": "Rice", "unit": "g", "stock_quantity": "999999", "low_stock_threshold": "800"},
    )
    assert response.status_code == 302
    ingredient.refresh_from_db()
    assert ingredient.stock_quantity == Decimal("5000")  # unchanged, no unrecorded change
    assert ingredient.low_stock_threshold == Decimal("800")  # other fields still editable
    assert not StockMovement.objects.exists()


def test_new_ingredient_from_admin_starts_with_no_stock(admin_client_logged_in):
    response = admin_client_logged_in.post(
        reverse("admin:menu_ingredient_add"),
        {"name": "Palm oil", "unit": "ml", "stock_quantity": "5000", "low_stock_threshold": "0"},
    )
    assert response.status_code == 302
    assert Ingredient.objects.get(name="Palm oil").stock_quantity == 0


def test_menu_item_page_shows_recipe_inline(admin_client_logged_in, sample_data, menu_item):
    response = admin_client_logged_in.get(
        reverse("admin:menu_menuitem_change", args=[menu_item.pk])
    )
    assert response.status_code == 200
    assert b"recipe_items-TOTAL_FORMS" in response.content
    assert b"Rice" in response.content


def test_admin_can_promote_a_customer_to_manager(admin_client_logged_in, customer):
    url = reverse("admin:accounts_user_change", args=[customer.pk])
    form = {
        "username": customer.username,
        "email": customer.email,
        "role": "manager",
        "is_active": "on",
        "date_joined_0": "2026-11-27",
        "date_joined_1": "10:00:00",
    }
    response = admin_client_logged_in.post(url, form)
    assert response.status_code == 302, response.content
    customer.refresh_from_db()
    assert customer.role == "manager"
    assert not customer.is_staff  # admin login stays a separate decision


def test_admin_add_user_defaults_to_customer(admin_client_logged_in, django_user_model):
    response = admin_client_logged_in.post(
        reverse("admin:accounts_user_add"),
        {
            "username": "newbie",
            "password1": PASSWORD,
            "password2": PASSWORD,
            "usable_password": "true",
            "role": "customer",
        },
    )
    assert response.status_code == 302
    assert django_user_model.objects.get(username="newbie").role == "customer"


def test_admin_reservation_form_reports_double_booking(admin_client_logged_in, customer, table):
    def post(start, end):
        return admin_client_logged_in.post(
            reverse("admin:tables_reservation_add"),
            {
                "customer": customer.pk,
                "table": table.pk,
                "party_size": 2,
                "starts_at_0": "2026-12-24",
                "starts_at_1": start,
                "ends_at_0": "2026-12-24",
                "ends_at_1": end,
                "status": "booked",
                "note": "",
            },
        )

    assert post("19:00:00", "21:00:00").status_code == 302
    clash = post("20:00:00", "22:00:00")
    assert clash.status_code == 200
    assert b"already booked for part of that time" in clash.content
    backwards = post("21:00:00", "19:00:00")
    assert backwards.status_code == 200
    assert b"must end after it starts" in backwards.content
    assert b"already booked" not in backwards.content
    assert Reservation.objects.count() == 1
