import pytest
from django.urls import reverse


@pytest.mark.django_db
def test_schema_is_public(api_client):
    response = api_client.get(reverse("schema"))
    assert response.status_code == 200
    assert b"CodeAlpha Restaurant Management API" in response.content


@pytest.mark.django_db
def test_schema_ignores_stale_bearer_token(api_client):
    api_client.credentials(HTTP_AUTHORIZATION="Bearer not-a-real-token")
    assert api_client.get(reverse("schema")).status_code == 200


@pytest.mark.django_db
def test_swagger_ui_is_public(api_client):
    assert api_client.get(reverse("swagger-ui")).status_code == 200


def test_root_redirects_to_swagger_ui(api_client):
    response = api_client.get("/")
    assert response.status_code == 302
    assert response["Location"] == reverse("swagger-ui")


def test_schema_generates_without_warnings():
    """drf-spectacular warns when it has to guess a body or response; treat that as a failure."""
    from django.core.management import call_command

    call_command("spectacular", "--validate", "--fail-on-warn", "--file", "/dev/null")


# --- every endpoint documents its body and its status codes -------------------

PUBLIC = {
    ("get", "/api/health/"),
    ("get", "/api/menu/"),
    ("get", "/api/tables/availability/"),
    ("post", "/api/auth/register/"),
    ("post", "/api/auth/token/"),
    ("post", "/api/auth/token/refresh/"),
}
# Logged-in users acting on their own account or bookings: no role check.
ANY_ROLE_PREFIXES = ("/api/auth/", "/api/me/")
# Actions that take no body on purpose.
NO_BODY = {
    ("post", "/api/me/reservations/{id}/cancel/"),
    ("post", "/api/menu/categories/{id}/deactivate/"),
    ("post", "/api/menu/items/{id}/deactivate/"),
}
CONFLICTS = {
    ("post", "/api/reservations/"),
    ("post", "/api/orders/"),
    ("delete", "/api/ingredients/{id}/"),
}


def _operations():
    from drf_spectacular.generators import SchemaGenerator

    schema = SchemaGenerator().get_schema(request=None, public=True)
    for path, ops in schema["paths"].items():
        for method, op in ops.items():
            yield method, path, op


OPERATIONS = list(_operations())


@pytest.mark.parametrize(("method", "path", "op"), OPERATIONS, ids=lambda v: str(v)[:40])
def test_every_operation_documents_its_responses(method, path, op):
    key = (method, path)
    codes = set(op["responses"])
    success = {"200", "201", "204", "205"} & codes
    assert success, f"{key}: no success response"
    if method in ("post", "put", "patch") and key not in NO_BODY:
        assert "requestBody" in op, f"{key}: request body not documented"
        assert "400" in codes, f"{key}: 400 not documented"
    if key in NO_BODY:
        assert "requestBody" not in op, f"{key}: documents a body it doesn't take"
    if key not in PUBLIC:
        assert "401" in codes, f"{key}: 401 not documented"
        if not path.startswith(ANY_ROLE_PREFIXES):
            assert "403" in codes, f"{key}: 403 not documented"
    if "{id}" in path:
        assert "404" in codes, f"{key}: 404 not documented"
    if key in CONFLICTS:
        assert "409" in codes, f"{key}: 409 not documented"
    for code, response in op["responses"].items():
        assert response.get("description") or response.get("content"), f"{key} {code}: empty"
