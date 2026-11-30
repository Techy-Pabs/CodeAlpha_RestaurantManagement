"""
Django settings for the CodeAlpha Restaurant Management API.

Everything secret or machine-specific comes from environment variables, read
from .env via django-environ (see .env.example).
"""

from datetime import datetime, timedelta
from pathlib import Path

import environ
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

env = environ.Env(
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, []),
    SECURE_COOKIES=(bool, False),
    SECURE_SSL_REDIRECT=(bool, False),
    DATABASE_CONN_MAX_AGE=(int, 60),
)
# Read key=value pairs from .env into the environment (real env vars win).
environ.Env.read_env(BASE_DIR / ".env")

SECRET_KEY = env("SECRET_KEY")
# Separate key for signing JWTs, so rotating it logs every API user out
# without touching sessions, password reset links or other SECRET_KEY uses.
JWT_SIGNING_KEY = env("JWT_SIGNING_KEY")
DEBUG = env("DEBUG")
ALLOWED_HOSTS = env("ALLOWED_HOSTS")


def env_list(name):
    """Comma-separated env var as a list, ignoring spaces and empty items."""
    return [item.strip() for item in env.str(name, default="").split(",") if item.strip()]


# Full origins (scheme + host) allowed to send POST forms, such as the admin
# login, e.g. https://your-app.onrender.com. Django checks this on HTTPS.
CSRF_TRUSTED_ORIGINS = env_list("CSRF_TRUSTED_ORIGINS")

# Render's proxy terminates HTTPS and forwards plain HTTP, adding
# X-Forwarded-Proto: https. This tells Django to trust that header, so
# request.is_secure() is right and the HTTPS redirect doesn't loop.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# Redirect every HTTP request to HTTPS. Off by default for local use.
SECURE_SSL_REDIRECT = env("SECURE_SSL_REDIRECT")
# Render's health check calls the container directly over plain HTTP, so
# the health endpoint must answer instead of redirecting.
SECURE_REDIRECT_EXEMPT = [r"^api/health/$"]
if SECURE_SSL_REDIRECT:
    # Tell browsers to use HTTPS only for this host. One day to start, so a
    # mistake wears off quickly. No subdomains and no preload list.
    SECURE_HSTS_SECONDS = 60 * 60 * 24
    SECURE_HSTS_INCLUDE_SUBDOMAINS = False
    SECURE_HSTS_PRELOAD = False


# Application definition

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Postgres-only features: the btree_gist extension and the exclusion
    # constraint that stops double-booking a table.
    "django.contrib.postgres",
    # Third-party
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",
    "drf_spectacular",
    # Local apps
    "accounts",
    "tables",
    "menu",
    "orders",
    "reports",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # Serves collected static files (admin CSS/JS) straight from gunicorn.
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# Database (PostgreSQL 16 from docker-compose.yml locally, Neon in production)

# Works with Neon's connection string as given: query options such as
# sslmode=require and channel_binding=require are passed to the driver.
DATABASES = {
    "default": env.db("DATABASE_URL"),
}
# Reuse a connection for up to this many seconds instead of reconnecting on
# every request (a TLS handshake to Neon costs noticeable time). 0 closes
# it after each request.
DATABASES["default"]["CONN_MAX_AGE"] = env("DATABASE_CONN_MAX_AGE")
# Check a reused connection before using it. Neon closes idle connections
# when it pauses the database, and this replaces them instead of failing.
DATABASES["default"]["CONN_HEALTH_CHECKS"] = True


# Custom user model. Must be set before the first migration.
AUTH_USER_MODEL = "accounts.User"

# Username lookup at login ignores letter case.
AUTHENTICATION_BACKENDS = ["accounts.backends.CaseInsensitiveModelBackend"]


# Password validation

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# Internationalization
# Times are stored in UTC (USE_TZ) and shown in Lagos time (UTC+1, no DST)
# in the admin and wherever Django converts to local time.

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Africa/Lagos"
USE_I18N = True
USE_TZ = True


# Reservations
# Opening hours and booking rules. Clock times are restaurant time
# (TIME_ZONE above, Africa/Lagos). A reservation lasts
# DEFAULT_DURATION_MINUTES and must end by CLOSING_TIME, so with the
# defaults the last start slot is 20:30.


def _clock_setting(name, default):
    raw = env.str(name, default=default).strip()
    try:
        return datetime.strptime(raw, "%H:%M").time()
    except ValueError:
        raise ImproperlyConfigured(
            f"{name} must be a 24-hour time like 11:00, not {raw!r}."
        ) from None


def _int_setting(name, default, minimum):
    raw = env.str(name, default=str(default)).strip()
    try:
        value = int(raw)
    except ValueError:
        raise ImproperlyConfigured(f"{name} must be a whole number, not {raw!r}.") from None
    if value < minimum:
        raise ImproperlyConfigured(f"{name} must be at least {minimum}, not {value}.")
    return value


OPENING_TIME = _clock_setting("OPENING_TIME", "11:00")
CLOSING_TIME = _clock_setting("CLOSING_TIME", "22:00")
# Reservations start every SLOT_MINUTES from OPENING_TIME (11:00, 11:30, ...).
SLOT_MINUTES = _int_setting("SLOT_MINUTES", 30, minimum=5)
DEFAULT_DURATION_MINUTES = _int_setting("DEFAULT_DURATION_MINUTES", 90, minimum=15)
# Furthest ahead a customer may book, and the least notice they must give.
MAX_DAYS_AHEAD = _int_setting("MAX_DAYS_AHEAD", 30, minimum=1)
MIN_LEAD_MINUTES = _int_setting("MIN_LEAD_MINUTES", 60, minimum=0)

_open_minutes = OPENING_TIME.hour * 60 + OPENING_TIME.minute
_close_minutes = CLOSING_TIME.hour * 60 + CLOSING_TIME.minute
if _open_minutes + DEFAULT_DURATION_MINUTES > _close_minutes:
    raise ImproperlyConfigured(
        "OPENING_TIME + DEFAULT_DURATION_MINUTES must not be after CLOSING_TIME "
        "(closing after midnight isn't supported)."
    )


# Static files

STATIC_URL = "static/"
# collectstatic copies every app's static files here; WhiteNoise serves them.
STATIC_ROOT = BASE_DIR / "staticfiles"

STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    # Adds a content hash to each file name and pre-compresses it, so
    # browsers can cache files forever and still get new versions.
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Warnings and errors (including the traceback of any 500) go to the
# console, where Docker and Render collect them.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "WARNING"},
}


# Proxies in front of the app, for finding the client's IP when throttling.
# Unset (or empty) keeps DRF's default; 0 means "ignore X-Forwarded-For".
_num_proxies = env.str("NUM_PROXIES", default="").strip()
NUM_PROXIES = int(_num_proxies) if _num_proxies else None
if NUM_PROXIES is not None and NUM_PROXIES < 0:
    raise ValueError("NUM_PROXIES must be 0 or more.")

# Django REST Framework
# Every endpoint needs a valid JWT unless the view opts out explicitly
# (permission_classes = [AllowAny]).
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
    "PAGE_SIZE": 20,
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    # Only views that set throttle_scope are throttled.
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.ScopedRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "register": "5/minute",
        "login": "5/minute",
    },
    "NUM_PROXIES": NUM_PROXIES,
}


# Simple JWT
SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=15),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "SIGNING_KEY": JWT_SIGNING_KEY,
}


# drf-spectacular (OpenAPI schema + Swagger UI)
SPECTACULAR_SETTINGS = {
    "TITLE": "CodeAlpha Restaurant Management API",
    "DESCRIPTION": "Tables, reservations, menu, inventory and orders. Log in at "
    "/api/auth/token/, then click Authorize and paste the access token.",
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
    # The schema and Swagger UI are public: no login, and a stale
    # Authorization header can't make them fail.
    "SERVE_PERMISSIONS": ["rest_framework.permissions.AllowAny"],
    "SERVE_AUTHENTICATION": [],
    "SWAGGER_UI_SETTINGS": {"persistAuthorization": True},
    # Reservations and orders both have a "status" field; name each set.
    "ENUM_NAME_OVERRIDES": {
        "ReservationStatusEnum": "tables.models.ReservationStatus",
        "OrderStatusEnum": "orders.models.OrderStatus",
    },
}


# Production hardening (only when DEBUG is off)
if not DEBUG:
    # Browsers must trust the declared Content-Type, not guess it.
    SECURE_CONTENT_TYPE_NOSNIFF = True
    # No page of this site may be shown inside a frame (clickjacking).
    X_FRAME_OPTIONS = "DENY"
    # Cookies only over HTTPS. Off by default so the admin login still works
    # over plain HTTP locally (e.g. the Docker setup on localhost:8004).
    # Set SECURE_COOKIES=True once the site is served over HTTPS.
    SESSION_COOKIE_SECURE = env("SECURE_COOKIES")
    CSRF_COOKIE_SECURE = env("SECURE_COOKIES")
