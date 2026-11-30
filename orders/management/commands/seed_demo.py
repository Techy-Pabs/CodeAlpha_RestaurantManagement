"""Load a demo restaurant: staff, customers, tables, a Nigerian menu, stock,
reservations and two weeks of orders.

Running it again puts the demo back to the same state. Demo rows are found by
their fixed names (usernames, table numbers, dish and ingredient names) and
updated in place. Then everything that changes as people use the demo is
rebuilt from scratch:

- reservations on the demo tables or by the demo customers,
- orders on the demo tables, or with demo dishes or demo ingredients, with
  their items, status history and stock movements,
- every stock movement of the demo ingredients, and their stock levels,
- the recipes of the demo dishes.

Users, dishes and ingredients that aren't part of the demo are left alone.

The history is written in bulk (a few dozen queries, so a sleeping free
server wakes up quickly), but it follows the same rules as the API: each
order takes exactly what the recipes say, a cancelled order gives it back,
and the stock movements of each ingredient add up to its stock.

Refuses to run when DEBUG is False unless --force is given. The password for
every demo account comes from DEMO_PASSWORD and is never printed.
"""

import os
import random
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import Role
from menu.models import Ingredient, MenuCategory, MenuItem, RecipeItem, StockMovement, StockReason
from orders.models import Order, OrderItem, OrderStatus, OrderStatusChange
from tables.booking import restaurant_tz
from tables.models import Reservation, ReservationStatus, Table

User = get_user_model()
D = Decimal
S = OrderStatus

# username: role
USERS = {
    "manager_ngozi": Role.MANAGER,
    "staff_tunde": Role.STAFF,
    "staff_halima": Role.STAFF,
    "customer_ada": Role.CUSTOMER,
    "customer_emeka": Role.CUSTOMER,
    "customer_bisi": Role.CUSTOMER,
}
STAFF = ["staff_tunde", "staff_halima"]

# table number: seats
TABLES = {1: 2, 2: 2, 3: 4, 4: 4, 5: 4, 6: 6, 7: 8, 8: 10}

# name: position
CATEGORIES = {"Starters": 1, "Mains": 2, "Sides": 3, "Drinks": 4}

# name: (unit, stock now, low-stock threshold)
INGREDIENTS = {
    "Rice": ("g", "18000", "5000"),
    "Chicken": ("pcs", "26", "10"),
    "Tomato and pepper blend": ("g", "9000", "2000"),
    "Vegetable oil": ("ml", "12000", "3000"),
    "Onions": ("g", "6000", "1500"),
    "Mixed vegetables": ("g", "4000", "1000"),
    "Yam": ("g", "15000", "4000"),
    "Ground egusi": ("g", "3000", "800"),
    # Below its threshold: on the stock alerts, though egusi soup can still be made.
    "Ugwu leaves": ("g", "700", "800"),
    "Palm oil": ("ml", "4000", "1000"),
    "Beef": ("g", "9000", "3000"),
    "Suya spice (yaji)": ("g", "900", "200"),
    # Below one portion of pepper soup (250 g): that dish is unavailable.
    "Goat meat": ("g", "150", "2000"),
    "Pepper soup spice": ("g", "500", "100"),
    "Flour": ("g", "8000", "2000"),
    "Sugar": ("g", "5000", "1000"),
    "Yeast": ("g", "400", "100"),
    "Plantain": ("pcs", "40", "12"),
    "Beans": ("g", "6000", "1500"),
    "Fanta": ("ml", "15000", "3000"),
    "Sprite": ("ml", "15000", "3000"),
    "Grenadine": ("ml", "1500", "300"),
    "Angostura bitters": ("ml", "300", "50"),
    "Cucumber": ("pcs", "12", "4"),
    # Just above its threshold: close to running low, not there yet.
    "Zobo leaves (dried hibiscus)": ("g", "450", "400"),
    "Pineapple": ("g", "4000", "1000"),
    "Ginger": ("g", "1500", "300"),
    "Bottled water": ("pcs", "60", "24"),
}

# name: (category, price in NGN, description, {ingredient: per portion})
DISHES = {
    "Beef Suya": (
        "Starters",
        "3000",
        "Thin-sliced beef with yaji spice, grilled and served with sliced onions.",
        {"Beef": "200", "Suya spice (yaji)": "15", "Onions": "30"},
    ),
    "Goat Meat Pepper Soup": (
        "Starters",
        "4000",
        "Goat meat in a hot, light broth with pepper soup spice.",
        {"Goat meat": "250", "Pepper soup spice": "10", "Onions": "20"},
    ),
    "Puff-Puff": (
        "Starters",
        "1500",
        "Six fried dough balls, lightly sweet.",
        {"Flour": "150", "Sugar": "30", "Yeast": "5", "Vegetable oil": "60"},
    ),
    "Jollof Rice and Chicken": (
        "Mains",
        "4500",
        "Party jollof cooked in tomato and pepper, with a piece of fried chicken.",
        {
            "Rice": "200",
            "Tomato and pepper blend": "120",
            "Vegetable oil": "30",
            "Onions": "40",
            "Chicken": "1",
        },
    ),
    "Fried Rice and Chicken": (
        "Mains",
        "4500",
        "Nigerian fried rice with mixed vegetables and a piece of fried chicken.",
        {
            "Rice": "200",
            "Mixed vegetables": "80",
            "Vegetable oil": "25",
            "Onions": "30",
            "Chicken": "1",
        },
    ),
    "Pounded Yam and Egusi": (
        "Mains",
        "5500",
        "Pounded yam with egusi soup, ugwu leaves and beef.",
        {
            "Yam": "400",
            "Ground egusi": "100",
            "Ugwu leaves": "60",
            "Palm oil": "40",
            "Beef": "120",
            "Onions": "20",
        },
    ),
    "Fried Plantain (Dodo)": (
        "Sides",
        "1200",
        "Ripe plantain, sliced and fried.",
        {"Plantain": "1", "Vegetable oil": "40"},
    ),
    "Moi Moi": (
        "Sides",
        "1500",
        "Steamed bean pudding with pepper and onions.",
        {"Beans": "120", "Tomato and pepper blend": "40", "Vegetable oil": "15", "Onions": "15"},
    ),
    "Chapman": (
        "Drinks",
        "2000",
        "Fanta and Sprite with grenadine, bitters and cucumber, over ice.",
        {
            "Fanta": "150",
            "Sprite": "150",
            "Grenadine": "20",
            "Angostura bitters": "3",
            "Cucumber": "0.25",
        },
    ),
    "Zobo": (
        "Drinks",
        "1000",
        "Chilled hibiscus drink with pineapple and ginger.",
        {"Zobo leaves (dried hibiscus)": "20", "Pineapple": "50", "Ginger": "10", "Sugar": "25"},
    ),
    "Bottled Water": ("Drinks", "500", "75 cl.", {"Bottled water": "1"}),
}

# How often each dish turns up in the order history (pepper soup sold well
# until the goat meat ran out).
POPULARITY = {
    "Jollof Rice and Chicken": 10,
    "Fried Rice and Chicken": 6,
    "Pounded Yam and Egusi": 5,
    "Beef Suya": 6,
    "Goat Meat Pepper Soup": 3,
    "Puff-Puff": 3,
    "Fried Plantain (Dodo)": 6,
    "Moi Moi": 3,
    "Chapman": 6,
    "Zobo": 5,
    "Bottled Water": 4,
}

# Deliveries during the two weeks: (days ago, ingredient, quantity)
RESTOCKS = [(7, "Rice", "10000"), (7, "Chicken", "40"), (4, "Beef", "5000")]

# Upcoming and past reservations: (customer, days from today, "HH:MM", table, party, status)
RESERVATIONS = [
    ("customer_ada", 1, "19:00", 3, 4, ReservationStatus.BOOKED),
    ("customer_emeka", 1, "19:00", 7, 6, ReservationStatus.BOOKED),
    ("customer_bisi", 2, "13:00", 1, 2, ReservationStatus.BOOKED),
    ("customer_ada", 2, "19:30", 8, 10, ReservationStatus.BOOKED),
    ("customer_emeka", 2, "20:00", 4, 3, ReservationStatus.BOOKED),
    ("customer_bisi", 3, "18:30", 6, 5, ReservationStatus.BOOKED),
    ("customer_emeka", 4, "12:30", 2, 2, ReservationStatus.CANCELLED),
    ("customer_ada", 5, "20:00", 5, 4, ReservationStatus.BOOKED),
    ("customer_bisi", -1, "19:00", 3, 3, ReservationStatus.COMPLETED),
    ("customer_emeka", -2, "20:00", 2, 2, ReservationStatus.NO_SHOW),
    ("customer_ada", -6, "13:30", 6, 6, ReservationStatus.COMPLETED),
]

HISTORY_DAYS = 14
# Fixed seed: every run plans the same orders, relative to today.
RANDOM_SEED = 2026


class Command(BaseCommand):
    help = "Load the demo restaurant, or put it back to its demo state."

    def add_arguments(self, parser):
        parser.add_argument(
            "--force",
            action="store_true",
            help="Run even when DEBUG is False (e.g. on a demo server).",
        )

    def handle(self, *args, force=False, **options):
        if not settings.DEBUG and not force:
            raise CommandError(
                "DEBUG is False, so this looks like production. "
                "Refusing to create demo accounts. Pass --force to run anyway."
            )
        password = os.environ.get("DEMO_PASSWORD", "")
        if not password:
            raise CommandError("Set DEMO_PASSWORD in the environment (or .env) first.")

        self.tz = restaurant_tz()
        self.now = timezone.now()
        self.today = timezone.localtime(self.now, self.tz).date()

        with transaction.atomic():
            users = {name: self._user(name, role, password) for name, role in USERS.items()}
            tables = self._tables()
            self._clear_activity(tables, users)
            dishes = self._menu()
            ingredients = self._ingredients()
            self._recipes(dishes, ingredients)
            self._reservations(users, tables)
            orders = self._orders(users, tables, dishes, ingredients)

        paid = sum(1 for o in orders if o.status == S.PAID)
        self.stdout.write(
            self.style.SUCCESS(
                f"Demo data ready: {len(USERS)} users ({', '.join(USERS)}), "
                f"{len(TABLES)} tables, {len(DISHES)} dishes, {len(INGREDIENTS)} ingredients, "
                f"{len(RESERVATIONS)} reservations, {len(orders)} orders ({paid} paid). "
                "Password: the DEMO_PASSWORD value."
            )
        )

    # --- helpers ----------------------------------------------------------------

    def _at(self, day, hhmm):
        return datetime.combine(day, time.fromisoformat(hhmm), tzinfo=self.tz)

    def _day(self, days_from_today):
        return self.today + timedelta(days=days_from_today)

    # --- people, tables and the menu ------------------------------------------

    def _user(self, username, role, password):
        user = User.objects.filter(username__iexact=username).first()
        if user is None:
            user = User(username=username)
        user.email = f"{username}@example.com"
        user.role = role
        user.is_active = True
        user.set_password(password)  # follows DEMO_PASSWORD if it changes
        user.save()
        return user

    def _tables(self):
        tables = {}
        for number, seats in TABLES.items():
            tables[number], _ = Table.objects.update_or_create(
                number=number, defaults={"seats": seats, "is_active": True}
            )
        return tables

    def _clear_activity(self, tables, users):
        """Delete what people did with the demo, so it can be rebuilt."""
        demo_orders = (
            Order.objects.filter(
                Q(table__in=tables.values())
                | Q(items__menu_item__name__in=DISHES)
                | Q(stock_movements__ingredient__name__in=INGREDIENTS)
            )
            .values_list("pk", flat=True)
            .distinct()
        )
        order_ids = list(demo_orders)
        # Movements first: they PROTECT their order and ingredient.
        StockMovement.objects.filter(
            Q(order_id__in=order_ids) | Q(ingredient__name__in=INGREDIENTS)
        ).delete()
        Order.objects.filter(pk__in=order_ids).delete()  # items and history cascade
        Reservation.objects.filter(
            Q(table__in=tables.values()) | Q(customer__in=users.values())
        ).delete()

    def _menu(self):
        categories = {}
        for name, position in CATEGORIES.items():
            categories[name], _ = MenuCategory.objects.update_or_create(
                name=name, defaults={"position": position, "is_active": True}
            )
        dishes = {}
        for name, (category, price, description, _) in DISHES.items():
            dishes[name], _ = MenuItem.objects.update_or_create(
                name=name,
                defaults={
                    "category": categories[category],
                    "price": D(price),
                    "description": description,
                    "is_active": True,
                },
            )
        return dishes

    def _ingredients(self):
        ingredients = {}
        for name, (unit, _, threshold) in INGREDIENTS.items():
            # Stock is set later, together with its movements.
            ingredients[name], _ = Ingredient.objects.update_or_create(
                name=name, defaults={"unit": unit, "low_stock_threshold": D(threshold)}
            )
        return ingredients

    def _recipes(self, dishes, ingredients):
        RecipeItem.objects.filter(menu_item__in=dishes.values()).delete()
        RecipeItem.objects.bulk_create(
            RecipeItem(menu_item=dishes[dish], ingredient=ingredients[name], quantity=D(qty))
            for dish, (*_, recipe) in DISHES.items()
            for name, qty in recipe.items()
        )

    def _reservations(self, users, tables):
        length = timedelta(minutes=settings.DEFAULT_DURATION_MINUTES)
        rows = []
        for customer, days, hhmm, table, party, status in RESERVATIONS:
            starts = self._at(self._day(days), hhmm)
            rows.append(
                Reservation(
                    customer=users[customer],
                    table=tables[table],
                    party_size=party,
                    starts_at=starts,
                    ends_at=starts + length,
                    status=status,
                )
            )
        created = Reservation.objects.bulk_create(rows)
        for reservation, (_, days, *_rest) in zip(created, RESERVATIONS, strict=True):
            # Booked a few days before (or, for later dates, a day or two ago).
            reservation.created_at = self.now - timedelta(days=max(2, -days + 3))
        Reservation.objects.bulk_update(created, ["created_at"])

    # --- orders and stock -------------------------------------------------------

    def _plan(self, users, tables):
        """The orders to create: (placed at, table, staff, [(dish, qty)], [(status, at)])."""
        rng = random.Random(RANDOM_SEED)
        names, weights = list(POPULARITY), list(POPULARITY.values())
        staff = [users[name] for name in STAFF]

        def lines():
            picks = {}
            for _ in range(rng.randint(1, 4)):
                dish = rng.choices(names, weights)[0]
                picks[dish] = min(picks.get(dish, 0) + rng.randint(1, 2), 4)
            return list(picks.items())

        def steps(placed, *rest):
            """Status moves after `placed`, each some minutes after the last."""
            moves, at = [], placed
            for status, minutes in rest:
                at += timedelta(minutes=minutes)
                moves.append((status, at))
            return moves

        plan = []
        for days_ago in range(HISTORY_DAYS, 0, -1):
            day = self._day(-days_ago)
            weekend = day.weekday() >= 4  # Friday to Sunday are busier
            count = rng.randint(8, 12) if weekend else rng.randint(5, 8)
            for _ in range(count):
                hhmm = f"{rng.randint(11, 21)}:{rng.choice(['00', '15', '30', '45'])}"
                placed = self._at(day, hhmm)
                table = tables[rng.randint(1, len(TABLES))]
                moves = steps(
                    placed,
                    (S.PREPARING, rng.randint(2, 6)),
                    (S.SERVED, rng.randint(15, 30)),
                    (S.PAID, rng.randint(25, 60)),
                )
                plan.append((placed, table, rng.choice(staff), lines(), moves))
        # One order cancelled before the kitchen started: its stock went back.
        cancelled_at = self._at(self._day(-5), "13:10")
        plan.append(
            (
                cancelled_at,
                tables[2],
                staff[0],
                [("Jollof Rice and Chicken", 2), ("Chapman", 2)],
                steps(cancelled_at, (S.CANCELLED, 4)),
            )
        )
        # Today: two paid earlier on, and three still in progress.
        for hours, table in ((3, 5), (2, 7)):
            placed = self.now - timedelta(hours=hours)
            moves = steps(placed, (S.PREPARING, 3), (S.SERVED, 20), (S.PAID, 30))
            plan.append((placed, tables[table], staff[1], lines(), moves))
        for minutes, table, moves in (
            (40, 3, [(S.PREPARING, 4), (S.SERVED, 25)]),
            (25, 6, [(S.PREPARING, 5)]),
            (8, 1, []),
        ):
            placed = self.now - timedelta(minutes=minutes)
            plan.append((placed, tables[table], staff[0], lines(), steps(placed, *moves)))
        return sorted(plan, key=lambda entry: entry[0])

    def _orders(self, users, tables, dishes, ingredients):
        plan = self._plan(users, tables)
        recipes = {name: recipe for name, (*_, recipe) in DISHES.items()}
        manager = users["manager_ngozi"]

        # 1. Orders, items and status history.
        orders = Order.objects.bulk_create(
            Order(
                table=table,
                created_by=by,
                status=moves[-1][0] if moves else S.PLACED,
                paid_at=dict(moves).get(S.PAID),
            )
            for _, table, by, _, moves in plan
        )
        items, history, movements = [], [], []
        used = defaultdict(D)  # net amount of each ingredient the orders kept
        for order, (placed, _, by, lines, moves) in zip(orders, plan, strict=True):
            order.created_at = placed
            order.updated_at = moves[-1][1] if moves else placed
            for dish, quantity in lines:
                items.append(
                    OrderItem(
                        order=order,
                        menu_item=dishes[dish],
                        quantity=quantity,
                        unit_price=dishes[dish].price,
                    )
                )
            previous = ""
            for status, at in [(S.PLACED, placed), *moves]:
                history.append(
                    OrderStatusChange(
                        order=order, from_status=previous, to_status=status, changed_by=by
                    )
                )
                history[-1].demo_at = at
                previous = status

            needs = defaultdict(D)
            for dish, quantity in lines:
                for name, per_portion in recipes[dish].items():
                    needs[name] += D(per_portion) * quantity
            for name, amount in sorted(needs.items(), key=lambda kv: ingredients[kv[0]].pk):
                movements.append(
                    self._movement(ingredients[name], -amount, StockReason.ORDER, by, placed, order)
                )
                used[name] += amount
            if order.status == S.CANCELLED:
                cancelled_at = moves[-1][1]
                for name, amount in sorted(needs.items(), key=lambda kv: ingredients[kv[0]].pk):
                    movements.append(
                        self._movement(
                            ingredients[name],
                            amount,
                            StockReason.ORDER_CANCELLED,
                            by,
                            cancelled_at,
                            order,
                        )
                    )
                    used[name] -= amount
        Order.objects.bulk_update(orders, ["created_at", "updated_at"])
        OrderItem.objects.bulk_create(items)
        history = OrderStatusChange.objects.bulk_create(history)
        for change in history:
            change.created_at = change.demo_at
        OrderStatusChange.objects.bulk_update(history, ["created_at"])

        # 2. Opening stock and deliveries, chosen so that after every order the
        #    stock ends at the level in INGREDIENTS.
        delivered = defaultdict(D)
        for days_ago, name, quantity in RESTOCKS:
            delivered[name] += D(quantity)
            movements.append(
                self._movement(
                    ingredients[name],
                    D(quantity),
                    StockReason.RESTOCK,
                    manager,
                    self._at(self._day(-days_ago), "09:00"),
                    note="Weekly delivery",
                )
            )
        opened_at = self._at(self._day(-HISTORY_DAYS - 1), "09:00")
        for name, (_, now_in_stock, _) in INGREDIENTS.items():
            opening = D(now_in_stock) + used[name] - delivered[name]
            if opening <= 0:  # a mistake in the tables above, not in anyone's data
                raise CommandError(f"Demo data is inconsistent: opening stock of {name}.")
            movements.append(
                self._movement(
                    ingredients[name],
                    opening,
                    StockReason.ADJUSTMENT,
                    manager,
                    opened_at,
                    note="Opening stock",
                )
            )
            ingredients[name].stock_quantity = D(now_in_stock)
        Ingredient.objects.bulk_update(ingredients.values(), ["stock_quantity"])
        movements = StockMovement.objects.bulk_create(movements)
        for movement in movements:
            movement.created_at = movement.demo_at
        StockMovement.objects.bulk_update(movements, ["created_at"])
        return orders

    @staticmethod
    def _movement(ingredient, change, reason, by, at, order=None, note=""):
        movement = StockMovement(
            ingredient=ingredient,
            change=change,
            reason=reason,
            order=order,
            created_by=by,
            note=note,
        )
        movement.demo_at = at
        return movement
