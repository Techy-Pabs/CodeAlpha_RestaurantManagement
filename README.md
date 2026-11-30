# CodeAlpha Restaurant Management

[![CI](https://github.com/Techy-Pabs/CodeAlpha_RestaurantManagement/actions/workflows/ci.yml/badge.svg)](https://github.com/Techy-Pabs/CodeAlpha_RestaurantManagement/actions/workflows/ci.yml)
[![Live demo](https://img.shields.io/badge/live%20demo-onrender.com-46e3b7)](https://codealpha-restaurant-usxa.onrender.com)

**Live demo:** https://codealpha-restaurant-usxa.onrender.com (it opens the
Swagger docs at [/api/docs/](https://codealpha-restaurant-usxa.onrender.com/api/docs/)).
It runs on Render's free plan, which sleeps when idle, so the first load can
take up to a minute. The demo data is reset on each restart, so changes you
make to it don't last.

A REST API for running a small restaurant: tables and reservations, the
menu and its recipes, ingredient stock, orders and sales reports. I built it
for the CodeAlpha Backend Development internship, Task 3.

The two problems I cared most about were a table that two people try to book
at the same moment, and a dish that two waiters order when there is only
enough stock for one. Both are settled by the database, not by hoping the
requests arrive one at a time, and both have tests that race two real
transactions against each other.

## Features

- Customers sign up, check which tables are free for a date and party size,
  book one, and cancel their own bookings before they start.
- The API picks the smallest free table that seats the party. A table can
  never be booked twice for overlapping times, even by two requests at once.
- Opening hours, slot length, booking length, how far ahead and how soon
  people can book all come from environment variables, in Lagos time.
- Managers run the menu (categories, dishes, prices) and give each dish a
  recipe: how much of each ingredient one portion uses.
- Ingredient stock is tracked in a ledger. Every change (opening stock,
  deliveries, orders, cancellations) is a stock movement with a reason, and
  the movements of an ingredient always add up to its stock.
- The public menu shows whether each dish can be made right now, based on
  the current stock.
- Staff place orders. The order takes its ingredients from stock all at
  once, or not at all, with a 409 that lists every ingredient that is short.
  Cancelling an order gives back exactly what it took.
- Orders move through a fixed workflow (placed, preparing, served, paid),
  and every move is kept in a history.
- Managers get three reports: sales per day, best-selling dishes, and stock
  alerts (low ingredients and dishes that can't be made).
- Three roles: customer, staff and manager. Swagger UI, a health check,
  Docker setup, demo data and CI.

## Tech stack

- Python 3.14, Django 5.2, Django REST Framework 3.18
- PostgreSQL 16, with the `btree_gist` extension for the booking constraint
- Simple JWT for tokens, with a refresh token blacklist
- drf-spectacular for the OpenAPI schema and Swagger UI
- gunicorn and WhiteNoise in the Docker image
- pytest and pytest-django for tests, ruff for linting and formatting
- GitHub Actions for CI

## Data model

| Model | What it holds | Key rules |
| --- | --- | --- |
| `User` | Django's user plus a `role` (`customer`, `staff` or `manager`) | Username and email unique ignoring case. Role must be one of the three. |
| `Table` | Number, seats, active flag | Number unique and at least 1. Seats from 1 to 20. Can't be deleted once it has bookings or orders. |
| `Reservation` | Customer, table, party size, start, end, status, note | Ends after it starts. No two `booked` reservations of one table overlap (exclusion constraint). |
| `MenuCategory` | Name, position on the menu, active flag | Name unique. |
| `MenuItem` | Category, name, description, price (NGN), active flag | Name unique, price above zero. Can't be deleted once ordered. |
| `Ingredient` | Name, unit (`g`, `ml` or `pcs`), stock, low-stock threshold | Stock and threshold never below zero. Can't be deleted once used in a recipe or with stock history. |
| `RecipeItem` | Dish, ingredient, quantity per portion | One line per ingredient per dish. Quantity above zero. |
| `StockMovement` | Ingredient, change, reason, order, who, note, time | Never edited. The sign must match the reason, and order movements must point at their order. |
| `Order` | Table, who took it, status, created, paid time | Status must be one of the five. |
| `OrderItem` | Order, dish, quantity, unit price | One line per dish per order. Keeps the price the dish had when ordered. |
| `OrderStatusChange` | Order, from status, to status, who, note, time | One row per move, starting with the move into `placed`. |

The rules in the last column are database constraints, so they also hold for
data written from the admin or the Django shell.

## How double booking is prevented

The `Reservation` table has a PostgreSQL exclusion constraint:

```python
ExclusionConstraint(
    name="reservation_no_overlap_per_table",
    expressions=[
        (TsTzRange("starts_at", "ends_at", RangeBoundary()), RangeOperators.OVERLAPS),
        ("table", RangeOperators.EQUAL),
    ],
    condition=Q(status=ReservationStatus.BOOKED),
)
```

It says: for the same table, no two booked reservations may have time ranges
that overlap. The ranges are `[start, end)`, so a booking can start at the
exact minute the previous one ends. Cancelled, completed and no-show rows
don't count. Comparing `table_id` with `=` inside a GiST index needs the
`btree_gist` extension, which the first migration of the `tables` app
creates.

Booking reads the free tables, then inserts into the smallest one. Between
that read and the insert, someone else may take the table. When that
happens, the constraint rejects our insert, and the code tries the next free
table. If none is left, the answer is 409 "No table available at that time".

**The race test.** `tables/tests/test_concurrency.py` runs two customers in
two threads, each with its own database connection and real transactions,
booking the last free table for the same slot. A plain race isn't enough,
because one request usually finishes before the other one reads, and then
the second sees the table taken and the test passes even with no constraint
at all. So both threads wait at a barrier right after reading "the table is
free" and before inserting. Only the constraint can stop the second insert.
With the constraint the result is one 201 and one 409. I dropped the
constraint and ran it again to check the test: both customers got a 201 for
the same table.

**The deadlock fix.** That same test failed about once in 25 runs with a
500. Unlike a unique index, an exclusion constraint can fail the second
insert with `deadlock detected` instead of an exclusion violation: both
inserts land, each waits for the other transaction to finish, and Postgres
cancels one of them. The other one goes ahead, so for the loser it means the
same thing as losing the table. The booking code now treats that error
(SQLSTATE `40P01`) like a constraint violation and tries the next table, and
40 repeated runs of the race test pass.

## How recipe-based stock works

Each dish has a recipe: grams, millilitres or pieces of each ingredient per
portion. Placing an order (`orders/services.py`) does this in one
transaction:

1. **Add up the needs.** For every line of the order, multiply the recipe by
   the quantity, and sum per ingredient. Two dishes that both use rice ask
   for their rice together, so the check is against the total.
2. **Lock in id order.** Lock every needed ingredient row with
   `SELECT ... FOR UPDATE`, always in ascending id order. Two orders that
   need the same ingredients lock them in the same order, so they queue
   instead of deadlocking. Cancelling and restocking follow the same order.
3. **All or nothing.** Check every ingredient first. If any is short, nothing
   is written and the answer is 409 with the full list:

   ```json
   {
     "detail": "Not enough stock for this order.",
     "shortages": [
       {"ingredient_id": 13, "ingredient": "Goat meat", "unit": "g",
        "needed": "500.000", "available": "150.000"}
     ]
   }
   ```

4. **Write it down.** Otherwise the order, its items (with today's prices),
   the new stock levels and one stock movement per ingredient are written
   together.

**The ledger.** Every change to an ingredient's stock writes a
`StockMovement` in the same transaction: `adjustment` for opening stock,
`restock` for deliveries, `order` when an order takes stock and
`order_cancelled` when it gives it back. Movements are never edited or
deleted, the admin shows them read-only, and check constraints make sure
the sign matches the reason. Stock can't be edited directly through the API
or the admin, so the movements of an ingredient always add up to its stock.

**Exact restore on cancel.** A placed order can be cancelled. The stock it
gives back is read from that order's own movements, not from the recipes as
they are now. If a manager changed the jollof recipe after the order was
placed, the cancellation still returns exactly what the order took.

**The race tests.** `orders/tests/test_concurrency.py` has two waiters order
the last piece of chicken at the same moment, again with a barrier right
after each reads the stock. With the row locks the second order can't read
until the first commits, so the result is one 201 and one 409, and the stock
never goes below zero. I swapped the lock for a plain read to check the test:
both waiters got the chicken. A second test sends two cancellations of the
same order at once, and the stock is given back only once, because the order
row is locked and its status is read again under the lock.

## Order workflow

```
placed --> preparing --> served --> paid
   |
   +--> cancelled   (gives back the stock the order took)

paid and cancelled are final.
```

Staff and managers move orders with `POST /api/orders/{id}/status/`. Moving
to `paid` sets `paid_at`. Any other move returns 400 with the current status
and the moves allowed from it. Each move locks the order row and writes the
new status and its history row in one transaction.

## Reports

All three are for managers only. Everyone else gets 403.

- `GET /api/reports/sales/?from=&to=` gives, for every day in the range,
  the number of paid orders, the revenue and the average order value, plus
  totals for the whole range. Both dates are included. With no dates you get
  today; with only `from`, from then until today. The range can be at most
  92 days.
- `GET /api/reports/top-items/?from=&to=&limit=` lists dishes from paid
  orders by quantity sold, with their revenue and how many orders included
  them. `limit` defaults to 10 (at most 100), and `by=revenue` ranks by
  revenue instead.
- `GET /api/reports/stock-alerts/` lists ingredients at or below their
  low-stock threshold, and dishes on the menu that can't be made right now,
  each with the ingredients that are short.

Revenue uses the price each dish was ordered at, so a later price change
doesn't rewrite past sales. Each report runs a fixed number of queries (one
for sales, one for top items, two for stock alerts), however many orders or
days there are, and tests check that.

**The Lagos day boundary.** Times are stored in UTC, but a restaurant's day
is a local day. Lagos is UTC+1, so an order paid at 00:30 on 5 December in
Lagos is 23:30 on 4 December in UTC. The reports group by the Lagos date
(`TruncDate` with the Africa/Lagos time zone) and filter on Lagos midnights,
so that order counts for 5 December. There is a test for exactly that case,
and it fails if the report uses UTC days.

## API endpoints

Interactive docs are at `/api/docs/` (Swagger UI) and the raw schema at
`/api/schema/`.

| Method | Path | Who | What it does |
| --- | --- | --- | --- |
| GET | `/api/health/` | Anyone | Health check (also checks the database) |
| POST | `/api/auth/register/` | Anyone | Create a customer account |
| POST | `/api/auth/token/` | Anyone | Log in: get access and refresh tokens |
| POST | `/api/auth/token/refresh/` | Anyone | Get a new access token |
| POST | `/api/auth/logout/` | Logged in | Blacklist a refresh token |
| GET | `/api/auth/me/` | Logged in | Your account |
| GET | `/api/tables/availability/` | Anyone | Free tables for `date` and `party_size`, for one `time` or the whole day |
| POST | `/api/reservations/` | Customer | Book a table |
| GET | `/api/reservations/` | Staff, manager | All reservations, `?date=` and `?status=` filters |
| POST | `/api/reservations/{id}/status/` | Staff, manager | Mark completed or no-show, once it has started |
| GET | `/api/me/reservations/` | Logged in | Your reservations |
| POST | `/api/me/reservations/{id}/cancel/` | Logged in | Cancel your own booking before it starts |
| GET | `/api/menu/` | Anyone | The menu, with `is_available` per dish |
| GET, POST | `/api/menu/categories/` | Manager | List or add categories |
| GET, PUT, PATCH | `/api/menu/categories/{id}/` | Manager | One category |
| POST | `/api/menu/categories/{id}/deactivate/` | Manager | Hide a category and its dishes |
| GET, POST | `/api/menu/items/` | Manager | List or add dishes |
| GET, PUT, PATCH | `/api/menu/items/{id}/` | Manager | One dish, with its recipe |
| POST | `/api/menu/items/{id}/deactivate/` | Manager | Take a dish off the menu |
| GET, POST | `/api/menu/recipe-items/` | Manager | Recipe lines, `?menu_item=` filter |
| GET, PUT, PATCH, DELETE | `/api/menu/recipe-items/{id}/` | Manager | One recipe line |
| GET, POST | `/api/ingredients/` | Manager | List (`?low_stock=true`) or add ingredients, with opening stock |
| GET, PUT, PATCH, DELETE | `/api/ingredients/{id}/` | Manager | One ingredient (stock itself can't be edited here) |
| POST | `/api/ingredients/{id}/restock/` | Manager | Add delivered stock |
| GET | `/api/ingredients/{id}/movements/` | Manager | Stock history, newest first |
| GET | `/api/orders/` | Staff, manager | Orders, newest first, `?status=` and `?date=` filters |
| POST | `/api/orders/` | Staff, manager | Place an order |
| GET | `/api/orders/{id}/` | Staff, manager | One order with items, total and history |
| POST | `/api/orders/{id}/status/` | Staff, manager | Move an order along the workflow |
| GET | `/api/reports/sales/` | Manager | Sales per day |
| GET | `/api/reports/top-items/` | Manager | Best-selling dishes |
| GET | `/api/reports/stock-alerts/` | Manager | Low stock and unavailable dishes |

## Auth and roles

1. `POST /api/auth/register/` with `username`, `email` and `password`. Every
   new account is a customer; sending a `role` is refused.
2. `POST /api/auth/token/` with `username` and `password`. You get an
   `access` token (valid 15 minutes) and a `refresh` token (valid 7 days).
3. Send `Authorization: Bearer <access>` with each request. In Swagger UI,
   click **Authorize** and paste the access token.
4. When the access token expires, `POST /api/auth/token/refresh/` with the
   refresh token. You get a new pair and the old refresh token stops working.
5. `POST /api/auth/logout/` with the refresh token blacklists it.

Login and sign-up are limited to 5 requests a minute per IP address.

| Role | Can do |
| --- | --- |
| Customer | Book tables, see and cancel their own bookings |
| Staff | See all reservations and mark them completed or no-show, place and move orders |
| Manager | Everything staff can, plus the menu, recipes, ingredients, stock and reports |

Only an admin can make someone staff or a manager, in the Django admin. The
role is separate from Django's `is_staff` flag, which only decides who may
log in to the admin.

In the admin, orders, order items and stock movements are read-only, and an
ingredient's stock can't be edited. Stock only changes through the API,
which records every change, so the admin can't make the ledger and the stock
disagree.

## Running with Docker

You need Docker with Compose.

```bash
cp .env.example .env
# Edit .env: set SECRET_KEY, JWT_SIGNING_KEY, POSTGRES_PASSWORD (and the
# same password inside DATABASE_URL) and DEMO_PASSWORD.
docker compose up --build
```

The web container waits for Postgres, runs the migrations and starts
gunicorn on http://localhost:8004. Swagger UI is at
http://localhost:8004/api/docs/ and the admin at http://localhost:8004/admin/.

To load demo data and create an admin account:

```bash
docker compose exec web python manage.py seed_demo
docker compose exec web python manage.py createsuperuser
```

Or set the three `DJANGO_SUPERUSER_*` variables in `.env`, and the container
creates the admin account itself on start.

`seed_demo` creates a manager (`manager_ngozi`), two staff (`staff_tunde`,
`staff_halima`) and three customers (`customer_ada`, `customer_emeka`,
`customer_bisi`), all with the `DEMO_PASSWORD` from `.env`. It also creates:

- 8 tables seating 2, 2, 4, 4, 4, 6, 8 and 10;
- a Nigerian menu of 11 dishes in 4 categories (starters, mains, sides,
  drinks), such as jollof rice, fried rice, pounded yam and egusi, suya,
  pepper soup, chapman and zobo, each with a real recipe over 28 ingredients;
- stock where goat meat and ugwu leaves are below their threshold, zobo
  leaves are close to it, and goat meat pepper soup can't be made;
- upcoming reservations, plus a few past and cancelled ones;
- over 100 paid orders spread over the last 14 days, two more paid today,
  three still in progress and one cancelled, with their status history and stock
  movements, so the reports have something to show.

Running it again puts the demo back to that state: demo accounts, tables,
dishes, recipes and stock are reset, and the bookings and orders on the demo
tables are rebuilt. Accounts, dishes and ingredients that aren't part of the
demo are left alone. It refuses to run when `DEBUG` is `False` unless you
pass `--force`.

## Running without Docker

You still need Postgres. The easiest way is to start only the database
container with `docker compose up -d db`, which listens on port 5437.

```bash
python3.14 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env        # then edit it as above
python manage.py migrate
python manage.py seed_demo
python manage.py runserver 8004
```

Port 8004 is also the web container's port, so run one or the other.

## Environment variables

| Variable | Example or default | What it does |
| --- | --- | --- |
| `SECRET_KEY` | *(required)* | Django's secret key |
| `JWT_SIGNING_KEY` | *(required)* | Signs JWTs. Keep it different from `SECRET_KEY`, so you can log every API user out without touching anything else |
| `DEBUG` | `False` | `True` only for local development |
| `ALLOWED_HOSTS` | `localhost,127.0.0.1` | Host names the app answers to |
| `DATABASE_URL` | `postgres://restaurant_user:change-me@localhost:5437/restaurant` | Database connection. Docker Compose points it at the `db` service inside the container |
| `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD` | `restaurant`, `restaurant_user` | Used by the Postgres container in Docker Compose |
| `DATABASE_CONN_MAX_AGE` | `60` | Seconds to reuse a database connection. `0` reconnects on every request |
| `OPENING_TIME`, `CLOSING_TIME` | `11:00`, `22:00` | Opening hours in Lagos time. Every booking must end by closing time |
| `SLOT_MINUTES` | `30` | Bookings start every this many minutes from opening |
| `DEFAULT_DURATION_MINUTES` | `90` | How long a booking holds its table |
| `MAX_DAYS_AHEAD` | `30` | Furthest ahead anyone can book |
| `MIN_LEAD_MINUTES` | `60` | Least notice a booking needs |
| `DEMO_PASSWORD` | *(unset)* | Password for the accounts `seed_demo` creates |
| `SEED_DEMO_ON_START` | `False` | `True` runs `seed_demo --force` every time the container starts |
| `DJANGO_SUPERUSER_USERNAME`, `DJANGO_SUPERUSER_EMAIL`, `DJANGO_SUPERUSER_PASSWORD` | *(unset)* | If all three are set, the container creates this admin account on start (once) |
| `CSRF_TRUSTED_ORIGINS` | *(unset)* | Full origins (with `https://`) allowed to submit forms such as the admin login |
| `SECURE_SSL_REDIRECT` | `False` | Redirect HTTP to HTTPS and send a one-day HSTS header. `/api/health/` is never redirected |
| `SECURE_COOKIES` | `False` | Session and CSRF cookies only over HTTPS (when `DEBUG=False`) |
| `NUM_PROXIES` | *(unset)* | Proxies in front of the app, so rate limits see each client's real IP |
| `WEB_CONCURRENCY` | `2` | gunicorn worker processes (Docker image only) |
| `PORT` | `8000` | Port gunicorn listens on inside the container (Docker image only). Render sets it |

A bad value in the booking settings (`9am`, or hours that leave no room for
one booking) stops the app at startup with a message naming the variable.

## Tests, linter and CI

```bash
pytest              # 584 tests, needs the Postgres container running
ruff check .
ruff format --check .
```

The tests cover availability and booking rules, the overlap constraint and
the booking race, the menu and recipes, the stock ledger, placing and
cancelling orders and both stock races, the order workflow, the reports
(including the Lagos day boundary and their query counts), the read-only
admin, every endpoint's Swagger documentation, the Docker entrypoint,
production settings and the demo data command.

GitHub Actions runs ruff and the full test suite against Postgres 16 on every
push and pull request, with `DEBUG=False` as in production.

## Secret check

A pre-commit hook in `.githooks/pre-commit` blocks a commit if it stages a
`.env` file or a key file, contains something that looks like a secret
(private keys, Django insecure keys, GitHub and AWS tokens), or contains any
value copied from your local `.env`. Turn it on once per clone:

```bash
git config core.hooksPath .githooks
```

## Deployment

The plan is: the API on [Render](https://render.com) as a free Docker web
service, and the database on [Neon](https://neon.tech) (free PostgreSQL).
The app stores no files and sends no email, so nothing else is needed.
Docker Compose is only for local development.

### What the container does when it starts

`docker/entrypoint.sh` runs these steps in order. If any of them fails, it
prints a line starting with `ERROR:` and exits without starting the app. On
Render the deploy is then marked as failed and the previous version keeps
serving.

1. Waits for the database (up to 30 seconds).
2. Applies migrations.
3. Creates the admin account from the `DJANGO_SUPERUSER_USERNAME`,
   `DJANGO_SUPERUSER_EMAIL` and `DJANGO_SUPERUSER_PASSWORD` variables, if
   all three are set and that username doesn't exist yet. An existing
   account is left alone, so a password you change in the admin isn't reset
   on the next start. The password is never printed.
4. Runs `seed_demo --force` if `SEED_DEMO_ON_START` is `True`.
5. Starts gunicorn on `0.0.0.0:$PORT` with `WEB_CONCURRENCY` workers.

Steps 3 and 4 exist because Render's free plan has no shell.

### 1. Create the database on Neon

1. Create a Neon project with PostgreSQL 16, in a region close to the Render
   region you'll pick.
2. On the project dashboard, open **Connect** and turn off **Connection
   pooling**, so you get the direct connection string (its host name doesn't
   contain `-pooler`). The app keeps its own connections open for up to a
   minute and runs migrations on every start, so it doesn't need the pooler.
3. Copy the connection string. It looks like this:

   ```
   postgresql://USER:PASSWORD@ep-example-123456.eu-central-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require
   ```

   Paste it into Render as `DATABASE_URL`, unchanged. The `sslmode` and
   `channel_binding` options are passed to the driver, so the connection is
   encrypted. The whole string is a secret, because it contains the password.

**The btree_gist extension.** The booking constraint needs `btree_gist`.
You don't have to create it by hand: the first migration of the `tables`
app runs `CREATE EXTENSION IF NOT EXISTS btree_gist` on the first start.
This works on Neon. `btree_gist` is one of the extensions Neon supports, and
since PostgreSQL 13 it is a trusted extension, so the database owner role in
Neon's connection string is allowed to create it. The migrations then create
the tables and the exclusion constraint.

### 2. Create the web service on Render

1. In Render, choose **New**, then **Web Service**, and connect this GitHub
   repository on the `main` branch.
2. Set **Language** to **Docker**. Render builds the `Dockerfile` in the
   project root. Leave the Docker command empty, so the image's own
   entrypoint and gunicorn command run.
3. Choose the **Free** instance type, in a region close to your Neon region.
4. Under **Advanced**, set **Health Check Path** to `/api/health/`. It
   returns 200 only when the database answers, and it's never redirected to
   HTTPS.
5. Add the environment variables below and create the service.

Every push to `main` then builds and deploys a new version.

**Check the real URL first (the lesson from Tasks 1 and 4).** Render builds
the address from the service name, but if that name is taken it adds a
suffix, so `codealpha-restaurant` can become something like
`codealpha-restaurant-x7k2.onrender.com`. That happened on both earlier
deployments. Django rejects any request whose host isn't in `ALLOWED_HOSTS`
(you get a 400), and the admin login fails its CSRF check if the origin
isn't in `CSRF_TRUSTED_ORIGINS`. So don't guess: right after creating the
service, copy the URL Render shows at the top of the service page, set
`ALLOWED_HOSTS` and `CSRF_TRUSTED_ORIGINS` to match it exactly, and let it
redeploy. Then check `https://<your-url>/api/health/` and log in to
`https://<your-url>/admin/`.

### Environment variables on Render

| Variable | Value | What it's for |
| --- | --- | --- |
| `SECRET_KEY` | A new random value, not your local one | Django's signing key for sessions, CSRF and password reset links |
| `JWT_SIGNING_KEY` | A different new random value | Signs the API's access and refresh tokens |
| `DEBUG` | `False` | Turns off debug pages and turns on the production hardening |
| `ALLOWED_HOSTS` | `codealpha-restaurant.onrender.com` (your real host, without `https://`) | The host name the app answers to |
| `CSRF_TRUSTED_ORIGINS` | `https://codealpha-restaurant.onrender.com` (your real URL) | Lets the admin login form work over HTTPS |
| `SECURE_SSL_REDIRECT` | `True` | Redirects HTTP to HTTPS and sends a one-day HSTS header |
| `SECURE_COOKIES` | `True` | Session and CSRF cookies over HTTPS only |
| `DATABASE_URL` | The Neon direct connection string, unchanged | How the app reaches the database |
| `NUM_PROXIES` | `1` | Lets rate limiting see each visitor's IP instead of Render's proxy (see Task 2's README for how to check it) |
| `DJANGO_SUPERUSER_USERNAME` | e.g. `admin` | Admin account created on start |
| `DJANGO_SUPERUSER_EMAIL` | Your email | That account's email |
| `DJANGO_SUPERUSER_PASSWORD` | A new strong password | Its password. It must pass Django's password checks, or startup stops with the reason |
| `SEED_DEMO_ON_START` | `True` for a demo, otherwise leave it out | Loads the demo restaurant on every start |
| `DEMO_PASSWORD` | A new random value | Password of the demo accounts. Required when `SEED_DEMO_ON_START` is `True` |
| `WEB_CONCURRENCY` | Optional, default `2` | gunicorn workers. Keep 2 on the free plan |
| `DATABASE_CONN_MAX_AGE` | Optional, default `60` | Seconds to reuse a database connection |
| `OPENING_TIME` | Optional, default `11:00` | Opening time, Lagos time |
| `CLOSING_TIME` | Optional, default `22:00` | Closing time, Lagos time. Every booking must end by then |
| `SLOT_MINUTES` | Optional, default `30` | Bookings start every this many minutes |
| `DEFAULT_DURATION_MINUTES` | Optional, default `90` | How long a booking holds its table |
| `MAX_DAYS_AHEAD` | Optional, default `30` | Furthest ahead anyone can book |
| `MIN_LEAD_MINUTES` | Optional, default `60` | Least notice a booking needs |

Not needed on Render: `PORT` (Render sets it) and `POSTGRES_DB`,
`POSTGRES_USER` and `POSTGRES_PASSWORD` (they only configure the local
database container).

Generate random values with:

```bash
python -c "import secrets; print(secrets.token_urlsafe(50))"
```

After the first successful deploy you can delete `DJANGO_SUPERUSER_USERNAME`,
`DJANGO_SUPERUSER_EMAIL` and `DJANGO_SUPERUSER_PASSWORD`. The account stays
in the database.

### Free plan behaviour

- **It sleeps.** A free Render web service sleeps after about 15 minutes
  without requests. The next request wakes it, which can take up to a
  minute, because the container also reruns migrations and the startup
  tasks. It's fast again once awake.
- **The demo resets on every wake-up** while `SEED_DEMO_ON_START` is `True`.
  Bookings and orders visitors made on the demo tables are replaced by the
  demo ones, and stock goes back to its demo levels. The 14 days of order
  history move along with the calendar, so the reports always have recent
  data.
- **Neon pauses too.** Neon's free plan suspends an idle database and resumes
  it on the next query, which adds a short delay. Connections Neon closed are
  detected and replaced (`CONN_HEALTH_CHECKS`), so they don't cause errors.
- **512 MB of RAM**, which is why the default is two gunicorn workers.
- **No shell.** Use the startup variables above instead of `manage.py`.

## Production notes

- The Docker image runs as an unprivileged user that owns nothing in the
  app folder. The app writes no files; everything it keeps is in Postgres.
  Static files (the admin's CSS and JS) are collected into the image and
  served by WhiteNoise with long cache headers.
- `docker/entrypoint.sh` waits for the database, runs migrations, creates
  the admin account and, if asked, loads demo data. If any step fails it
  stops with an `ERROR:` line and the app never starts half set up.
- Orders that need the same ingredient wait for each other's row locks.
  Each order holds them for a few milliseconds, which is fine for one
  restaurant. A very busy kitchen with one ingredient in every dish would
  see orders queue on that row.
- The reports read straight from the orders tables. Sales filter on
  `paid_at`; with many years of orders an index on `paid_at` would keep them
  fast.
- Rate limit counters live in each gunicorn worker's memory, so with two
  workers a client can get roughly twice the limit. Point `CACHES` at Redis
  for strict limits.

## Screenshots

Taken from the Docker setup after running `seed_demo`.

### Swagger UI

![Swagger UI](docs/screenshots/swagger.png)

### Free tables for a party of four on a given date

![Availability](docs/screenshots/availability.png)

### The public menu, with goat meat pepper soup unavailable

![Menu](docs/screenshots/menu.png)

### An order refused for short stock

Two portions of pepper soup need 500 g of goat meat and there are 150 g, so
the order gets a 409 and nothing is taken from stock.

![Short stock](docs/screenshots/short-stock.png)

### Sales report

![Sales report](docs/screenshots/sales-report.png)

### Stock alerts

![Stock alerts](docs/screenshots/stock-alerts.png)

### Admin: a paid order with its items and status history (read-only)

![Admin order page](docs/screenshots/admin-order.png)
