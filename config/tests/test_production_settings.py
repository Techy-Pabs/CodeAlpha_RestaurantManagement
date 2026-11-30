"""Production settings read from the environment, and how they behave."""

import json
import os
import runpy
import subprocess
import sys
from pathlib import Path

import pytest
from django.urls import reverse

BASE_DIR = Path(__file__).resolve().parents[2]

NEW_VARS = [
    "CSRF_TRUSTED_ORIGINS",
    "SECURE_SSL_REDIRECT",
    "SECURE_COOKIES",
    "NUM_PROXIES",
    "DATABASE_CONN_MAX_AGE",
    "DEBUG",
]

SETTINGS_JSON = (
    "import json; from config import settings as s; "
    "db = s.DATABASES['default']; "
    "print(json.dumps({"
    "'debug': s.DEBUG, "
    "'csrf': s.CSRF_TRUSTED_ORIGINS, 'redirect': s.SECURE_SSL_REDIRECT, "
    "'exempt': s.SECURE_REDIRECT_EXEMPT, 'proxy': s.SECURE_PROXY_SSL_HEADER, "
    "'hsts': getattr(s, 'SECURE_HSTS_SECONDS', 0), "
    "'hsts_sub': getattr(s, 'SECURE_HSTS_INCLUDE_SUBDOMAINS', False), "
    "'preload': getattr(s, 'SECURE_HSTS_PRELOAD', False), "
    "'secure_cookies': getattr(s, 'SESSION_COOKIE_SECURE', False), "
    "'csrf_cookie_secure': getattr(s, 'CSRF_COOKIE_SECURE', False), "
    "'nosniff': getattr(s, 'SECURE_CONTENT_TYPE_NOSNIFF', False), "
    "'frame': getattr(s, 'X_FRAME_OPTIONS', None), "
    "'num_proxies': s.REST_FRAMEWORK['NUM_PROXIES'], "
    "'max_age': db['CONN_MAX_AGE'], 'health_checks': db['CONN_HEALTH_CHECKS'], "
    "'options': db.get('OPTIONS', {}), "
    "'static': s.STORAGES['staticfiles'], "
    "'root_log': s.LOGGING['root'], "
    "'middleware': s.MIDDLEWARE}))"
)


def run_settings(**overrides):
    """Import config.settings in a fresh process with the given env vars.

    Settings are read once at import time, so each case needs its own process.
    DEBUG defaults to False here, as in production.
    """
    env = {k: v for k, v in os.environ.items() if k not in NEW_VARS}
    env["DEBUG"] = "False"
    env.update(overrides)
    return subprocess.run(
        [sys.executable, "-c", SETTINGS_JSON], cwd=BASE_DIR, env=env, capture_output=True, text=True
    )


def load_settings(**overrides):
    result = run_settings(**overrides)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_local_defaults():
    s = load_settings()
    assert s["debug"] is False
    assert s["csrf"] == []
    assert s["redirect"] is False
    assert s["hsts"] == 0
    assert s["secure_cookies"] is False
    assert s["num_proxies"] is None
    assert s["max_age"] == 60
    assert s["health_checks"] is True
    assert s["proxy"] == ["HTTP_X_FORWARDED_PROTO", "https"]


def test_debug_off_turns_on_basic_hardening():
    s = load_settings()
    assert s["nosniff"] is True
    assert s["frame"] == "DENY"


def test_errors_are_logged_to_the_console():
    assert load_settings()["root_log"] == {"handlers": ["console"], "level": "WARNING"}


def test_whitenoise_serves_static_files_right_after_security_middleware():
    s = load_settings()
    assert s["middleware"][:2] == [
        "django.middleware.security.SecurityMiddleware",
        "whitenoise.middleware.WhiteNoiseMiddleware",
    ]
    assert s["static"]["BACKEND"] == "whitenoise.storage.CompressedManifestStaticFilesStorage"


def test_empty_values_behave_like_unset():
    s = load_settings(CSRF_TRUSTED_ORIGINS="", NUM_PROXIES="", SECURE_SSL_REDIRECT="")
    assert s["csrf"] == []
    assert s["num_proxies"] is None
    assert s["redirect"] is False


def test_csrf_trusted_origins_is_a_list():
    s = load_settings(CSRF_TRUSTED_ORIGINS="https://a.onrender.com, https://b.example.com,")
    assert s["csrf"] == ["https://a.onrender.com", "https://b.example.com"]


@pytest.mark.parametrize(("value", "expected"), [("0", 0), ("1", 1), ("2", 2)])
def test_num_proxies(value, expected):
    assert load_settings(NUM_PROXIES=value)["num_proxies"] == expected


def test_ssl_redirect_turns_on_one_day_hsts_without_preload():
    s = load_settings(SECURE_SSL_REDIRECT="True")
    assert s["redirect"] is True
    assert s["hsts"] == 86400
    assert s["hsts_sub"] is False
    assert s["preload"] is False
    assert s["exempt"] == [r"^api/health/$"]


def test_secure_cookies():
    s = load_settings(SECURE_COOKIES="True")
    assert s["secure_cookies"] is True
    assert s["csrf_cookie_secure"] is True


def test_neon_connection_string_keeps_ssl_options():
    url = (
        "postgresql://user:pw@ep-example-123.eu-central-1.aws.neon.tech/neondb"
        "?sslmode=require&channel_binding=require"
    )
    s = load_settings(DATABASE_URL=url, DATABASE_CONN_MAX_AGE="0")
    assert s["options"] == {"sslmode": "require", "channel_binding": "require"}
    assert s["max_age"] == 0


# --- HTTPS redirect behaviour (SecurityMiddleware reads settings per client) ---


@pytest.fixture
def https_on(settings):
    settings.SECURE_SSL_REDIRECT = True
    settings.SECURE_HSTS_SECONDS = 86400


@pytest.mark.django_db
def test_plain_http_is_redirected_to_https(https_on, api_client):
    response = api_client.get(reverse("menu:menu"))
    assert response.status_code == 301
    assert response["Location"].startswith("https://")


@pytest.mark.django_db
def test_health_check_is_not_redirected(https_on, api_client):
    response = api_client.get(reverse("health"))
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db
def test_request_forwarded_as_https_is_served_with_hsts(https_on, api_client):
    response = api_client.get(reverse("menu:menu"), HTTP_X_FORWARDED_PROTO="https")
    assert response.status_code == 200
    assert response["Strict-Transport-Security"] == "max-age=86400"


# --- gunicorn.conf.py ---


def gunicorn_conf(monkeypatch, **env):
    for name in ("PORT", "WEB_CONCURRENCY"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return runpy.run_path(str(BASE_DIR / "gunicorn.conf.py"))


def test_gunicorn_local_defaults(monkeypatch):
    conf = gunicorn_conf(monkeypatch)
    assert conf["bind"] == "0.0.0.0:8000"
    assert conf["workers"] == 2
    assert conf["accesslog"] == "-"


def test_gunicorn_uses_render_port_and_web_concurrency(monkeypatch):
    conf = gunicorn_conf(monkeypatch, PORT="10000", WEB_CONCURRENCY="3")
    assert conf["bind"] == "0.0.0.0:10000"
    assert conf["workers"] == 3


@pytest.mark.parametrize("value", ["abc", "0", "-1"])
def test_gunicorn_rejects_bad_worker_count(monkeypatch, value):
    with pytest.raises(SystemExit, match="WEB_CONCURRENCY"):
        gunicorn_conf(monkeypatch, WEB_CONCURRENCY=value)


@pytest.mark.parametrize("value", ["abc", "0"])
def test_gunicorn_rejects_bad_port(monkeypatch, value):
    with pytest.raises(SystemExit, match="PORT"):
        gunicorn_conf(monkeypatch, PORT=value)
