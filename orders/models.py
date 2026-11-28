from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

from menu.models import MenuItem
from tables.models import Table


class OrderStatus(models.TextChoices):
    PLACED = "placed", "Placed"
    PREPARING = "preparing", "Preparing"
    SERVED = "served", "Served"
    PAID = "paid", "Paid"
    CANCELLED = "cancelled", "Cancelled"


class Order(models.Model):
    # PROTECT: a table with order history can't be deleted (deactivate it).
    table = models.ForeignKey(Table, on_delete=models.PROTECT, related_name="orders")
    # The staff member who took the order. Kept as NULL if their account goes.
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders_taken",
    )
    status = models.CharField(
        max_length=20, choices=OrderStatus.choices, default=OrderStatus.PLACED
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    paid_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "created_at"])]
        constraints = [
            models.CheckConstraint(
                condition=Q(status__in=OrderStatus.values), name="order_status_valid"
            ),
        ]

    def __str__(self):
        return f"Order #{self.pk} ({self.table}, {self.get_status_display()})"

    @property
    def total(self):
        return sum((item.line_total for item in self.items.all()), Decimal("0"))


class OrderItem(models.Model):
    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="items")
    # PROTECT: a dish that was ever ordered can't be deleted (deactivate it).
    menu_item = models.ForeignKey(MenuItem, on_delete=models.PROTECT, related_name="order_items")
    quantity = models.PositiveSmallIntegerField(validators=[MinValueValidator(1)])
    # Price per portion when ordered (NGN), so later price changes don't
    # rewrite old bills. Filled in from the menu item if left empty.
    unit_price = models.DecimalField(max_digits=10, decimal_places=2, blank=True)

    class Meta:
        ordering = ["pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["order", "menu_item"],
                name="orderitem_unique_menu_item_per_order",
                violation_error_message="This dish is already on the order; change its quantity.",
            ),
            models.CheckConstraint(
                condition=Q(quantity__gte=1), name="orderitem_quantity_positive"
            ),
        ]

    def __str__(self):
        return f"{self.quantity} × {self.menu_item}"

    def save(self, *args, **kwargs):
        if self.unit_price is None:
            self.unit_price = self.menu_item.price
        super().save(*args, **kwargs)

    @property
    def line_total(self):
        return self.unit_price * self.quantity


class OrderStatusChange(models.Model):
    """One step in an order's life. The first row (from_status "") is its creation."""

    order = models.ForeignKey(Order, on_delete=models.CASCADE, related_name="status_changes")
    from_status = models.CharField(max_length=20, choices=OrderStatus.choices, blank=True)
    to_status = models.CharField(max_length=20, choices=OrderStatus.choices)
    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="order_status_changes",
    )
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=Q(from_status__in=[*OrderStatus.values, ""]),
                name="orderstatuschange_from_valid",
            ),
            models.CheckConstraint(
                condition=Q(to_status__in=OrderStatus.values),
                name="orderstatuschange_to_valid",
            ),
        ]

    def __str__(self):
        return f"Order #{self.order_id}: {self.from_status or 'new'} → {self.to_status}"
