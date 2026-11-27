from django.contrib.auth.models import AbstractUser, UserManager
from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

DUPLICATE_USERNAME = "A user with that username already exists."
INVALID_ROLE = "Choose a role: customer, staff or manager."


class Role(models.TextChoices):
    CUSTOMER = "customer", "Customer"
    STAFF = "staff", "Staff"
    MANAGER = "manager", "Manager"


class RestaurantUserManager(UserManager):
    def create_superuser(self, username, email=None, password=None, **extra_fields):
        # A superuser runs the restaurant, so they are a manager unless told
        # otherwise (createsuperuser never asks for a role).
        extra_fields.setdefault("role", Role.MANAGER)
        return super().create_superuser(username, email, password, **extra_fields)


class User(AbstractUser):
    """Project user.

    Customers book tables. Staff take orders and serve them. Managers also run
    the menu and stock. Everyone signs up as a customer; only the admin can
    promote someone to staff or manager.

    The role is about the restaurant. Django's is_staff flag is separate: it
    only controls who may log in to the admin site.
    """

    role = models.CharField(max_length=20, choices=Role.choices, default=Role.CUSTOMER)

    objects = RestaurantUserManager()

    class Meta(AbstractUser.Meta):
        constraints = [
            # Usernames are unique ignoring case: "Alice" blocks "alice".
            # The username is still stored exactly as typed.
            models.UniqueConstraint(
                Lower("username"),
                name="user_username_ci_unique",
                violation_error_message=DUPLICATE_USERNAME,
            ),
            # Emails are unique ignoring case. Blank emails (e.g. a superuser
            # created without one) are left out so several can coexist.
            models.UniqueConstraint(
                Lower("email"),
                condition=~Q(email=""),
                name="user_email_ci_unique",
            ),
            # role is always one of the three choices, never blank.
            models.CheckConstraint(
                condition=Q(role__in=Role.values),
                name="user_role_valid",
                violation_error_message=INVALID_ROLE,
            ),
        ]

    def save(self, *args, **kwargs):
        # Normalise here, not only in the API serializer, so users created in
        # the admin, the shell or a data migration are stored the same way.
        self.email = (self.email or "").strip().lower()
        super().save(*args, **kwargs)

    @property
    def is_customer(self):
        return self.role == Role.CUSTOMER

    @property
    def is_staff_member(self):
        """Restaurant staff (the role). Not Django's is_staff admin flag."""
        return self.role == Role.STAFF

    @property
    def is_manager(self):
        return self.role == Role.MANAGER

    def __str__(self):
        return self.username
