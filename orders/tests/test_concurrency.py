"""Two waiters order the last of the chicken at the same moment: exactly one gets it.

transaction=True gives real committed transactions on separate connections.

To force the dangerous interleaving, each order waits at a barrier right
after reading (and locking) the stock, before checking and writing it.

- With the row locks, the second order can't even read the stock until the
  first commits. The barrier times out, the first order goes ahead, and the
  second then reads the reduced stock and gets a 409.
- Without the locks, both read 4 pieces, the barrier lets them through
  together, and both take the chicken: two 201s and oversold stock.
"""

import threading
from decimal import Decimal

import pytest
from django.db import connection

from menu.models import StockMovement, StockReason
from orders import services
from orders.models import Order

from .conftest import client_for, dish, ingredient, stock_of
from .test_orders_api import order

BARRIER_TIMEOUT = 3  # seconds a locked-out order keeps the other one waiting


@pytest.mark.django_db(transaction=True)
def test_two_orders_racing_for_the_last_stock(django_user_model, monkeypatch):
    from tables.models import Table

    table = Table.objects.create(number=1, seats=4)
    chicken = ingredient("Chicken", "4", unit="pcs")
    plate = dish("Chicken plate", "5000.00", [(chicken, "1")])
    make = django_user_model.objects.create_user
    waiters = [
        make(username=f"waiter{n}", email=f"w{n}@example.com", password="x", role="staff")
        for n in (1, 2)
    ]

    both_have_read = threading.Barrier(len(waiters))
    real_lock = services.lock_ingredients

    def lock_then_wait(ids):
        rows = real_lock(ids)
        try:
            both_have_read.wait(timeout=BARRIER_TIMEOUT)
        except threading.BrokenBarrierError:
            pass  # the other order is blocked on our lock: carry on alone
        return rows

    monkeypatch.setattr(services, "lock_ingredients", lock_then_wait)

    results, errors = {}, []

    def attempt(user):
        try:
            results[user.username] = order(client_for(user), table, (plate, 4))
        except Exception as exc:  # surface thread failures in the main thread
            errors.append(exc)
        finally:
            connection.close()  # each thread opened its own DB connection

    threads = [threading.Thread(target=attempt, args=(w,)) for w in waiters]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not errors, errors
    codes = sorted(r.status_code for r in results.values())
    assert codes == [201, 409], codes
    loser = next(r for r in results.values() if r.status_code == 409)
    [shortage] = loser.data["shortages"]
    assert (shortage["needed"], shortage["available"]) == ("4.000", "0.000")
    assert stock_of(chicken) == [Decimal("0")]
    assert Order.objects.count() == 1
    assert StockMovement.objects.filter(reason=StockReason.ORDER).count() == 1


@pytest.mark.django_db(transaction=True)
def test_two_cancels_of_one_order_give_the_stock_back_once(django_user_model, monkeypatch):
    """The order row is locked and its status re-read, so only one cancel wins."""
    from orders import workflow
    from tables.models import Table

    from .test_orders_api import advance

    table = Table.objects.create(number=1, seats=4)
    chicken = ingredient("Chicken", "4", unit="pcs")
    plate = dish("Chicken plate", "5000.00", [(chicken, "1")])
    make = django_user_model.objects.create_user
    waiters = [
        make(username=f"waiter{n}", email=f"w{n}@example.com", password="x", role="staff")
        for n in (1, 2)
    ]
    pk = order(client_for(waiters[0]), table, (plate, 3)).data["id"]

    both_have_read = threading.Barrier(len(waiters))
    real_allowed = workflow.allowed_moves

    def read_then_wait(status):  # called right after the status is read
        try:
            both_have_read.wait(timeout=BARRIER_TIMEOUT)
        except threading.BrokenBarrierError:
            pass
        return real_allowed(status)

    monkeypatch.setattr(workflow, "allowed_moves", read_then_wait)

    results, errors = [], []

    def attempt(user):
        try:
            results.append(advance(client_for(user), pk, "cancelled"))
        except Exception as exc:
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=attempt, args=(w,)) for w in waiters]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert not errors, errors
    assert sorted(r.status_code for r in results) == [200, 400]
    assert stock_of(chicken) == [Decimal("4")]  # not 7
    assert StockMovement.objects.filter(reason=StockReason.ORDER_CANCELLED).count() == 1
