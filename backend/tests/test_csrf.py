"""CSRF double-submit and Origin checks for cookie-authenticated writes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.csrf import normalise_origin, trusted_origins
from app.core.security import CSRF_COOKIE_NAME, SESSION_COOKIE_NAME

MakeClient = Callable[..., TestClient]

ALLOWED_ORIGIN = "http://localhost:3000"
FRONTEND = "https://app.example.com"
TOKEN = "csrf-token-0123456789abcdef0123456789abcdef"  # noqa: S105 - test value
SESSION_SECRET = "test-session-secret-0123456789abcdef0123456789"  # noqa: S105
MALFORMED = "short-bad"


def _echo() -> dict[str, bool]:
    return {"ok": True}


ROUTES = [("/api/test/write", ["GET", "POST", "PUT", "PATCH", "DELETE"], _echo)]


@pytest.fixture
def client(make_client: MakeClient) -> TestClient:
    return make_client(
        routes=ROUTES,
        frontend_url=FRONTEND,
        cors_origins=[ALLOWED_ORIGIN],
        session_secret=SESSION_SECRET,
    )


def _signed_in(client: TestClient, csrf: str | None = TOKEN) -> TestClient:
    client.cookies.set(SESSION_COOKIE_NAME, "session-value")
    if csrf is not None:
        client.cookies.set(CSRF_COOKIE_NAME, csrf)
    return client


def _assert_csrf_failed(response: Any) -> None:
    assert response.status_code == 403
    body = response.json()
    assert set(body) == {"error"}
    assert body["error"]["code"] == "csrf_failed"
    assert set(body["error"]) == {"code", "message"}


# ------------------------------------------------------------ double submit


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_cookie_write_without_header_is_rejected(client: TestClient, method: str) -> None:
    _assert_csrf_failed(_signed_in(client).request(method, "/api/test/write"))


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_cookie_write_with_matching_header_is_allowed(client: TestClient, method: str) -> None:
    response = _signed_in(client).request(
        method, "/api/test/write", headers={"X-CSRF-Token": TOKEN}
    )

    assert response.status_code == 200


def test_header_that_does_not_match_the_cookie_is_rejected(client: TestClient) -> None:
    response = _signed_in(client).post("/api/test/write", headers={"X-CSRF-Token": TOKEN + "x"})

    _assert_csrf_failed(response)


def test_header_without_csrf_cookie_is_rejected(client: TestClient) -> None:
    response = _signed_in(client, csrf=None).post(
        "/api/test/write", headers={"X-CSRF-Token": TOKEN}
    )

    _assert_csrf_failed(response)


def test_empty_header_and_cookie_are_rejected(client: TestClient) -> None:
    response = _signed_in(client, csrf="").post("/api/test/write", headers={"X-CSRF-Token": ""})

    _assert_csrf_failed(response)


def test_safe_methods_are_not_checked(client: TestClient) -> None:
    assert _signed_in(client).get("/api/test/write").status_code == 200


def test_guest_write_without_session_cookie_needs_no_token(client: TestClient) -> None:
    client.cookies.set(CSRF_COOKIE_NAME, TOKEN)

    assert client.post("/api/test/write").status_code == 200
    assert client.post("/api/test/write", headers={"Origin": FRONTEND}).status_code == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://app.example.com"])
def test_cross_site_origin_is_rejected_without_a_session_cookie(
    client: TestClient, method: str, origin: str
) -> None:
    """Login CSRF: a cross-site form POST has no session cookie yet, but the
    Origin allow-list still applies."""
    _assert_csrf_failed(client.request(method, "/api/test/write", headers={"Origin": origin}))


@pytest.mark.parametrize(
    "origin", [ALLOWED_ORIGIN, FRONTEND, "HTTPS://APP.EXAMPLE.COM", "http://testserver"]
)
def test_trusted_origin_without_a_session_cookie_is_allowed(
    client: TestClient, origin: str
) -> None:
    assert client.post("/api/test/write", headers={"Origin": origin}).status_code == 200


def test_cross_site_safe_method_is_not_checked(client: TestClient) -> None:
    response = client.get("/api/test/write", headers={"Origin": "https://evil.example"})

    assert response.status_code == 200


def test_bearer_only_request_is_not_blocked(client: TestClient, api_token: str) -> None:
    response = client.post("/api/test/write", headers={"Authorization": f"Bearer {api_token}"})

    assert response.status_code == 200


def test_bearer_request_from_a_cross_site_origin_is_rejected(
    client: TestClient, api_token: str
) -> None:
    """API clients send no Origin; a browser page on another site does."""
    response = client.post(
        "/api/test/write",
        headers={"Authorization": f"Bearer {api_token}", "Origin": "https://evil.example"},
    )

    _assert_csrf_failed(response)


# ------------------------------------------------------------------ Origin


@pytest.mark.parametrize("origin", ["https://evil.example", "null", "http://app.example.com"])
def test_cross_site_origin_is_rejected_even_with_a_valid_token(
    client: TestClient, origin: str
) -> None:
    response = _signed_in(client).post(
        "/api/test/write", headers={"X-CSRF-Token": TOKEN, "Origin": origin}
    )

    _assert_csrf_failed(response)


@pytest.mark.parametrize(
    "origin", [ALLOWED_ORIGIN, FRONTEND, "HTTPS://APP.EXAMPLE.COM", "http://testserver"]
)
def test_trusted_origin_is_allowed(client: TestClient, origin: str) -> None:
    """CORS origins, the frontend origin and the API's own origin are trusted."""
    response = _signed_in(client).post(
        "/api/test/write", headers={"X-CSRF-Token": TOKEN, "Origin": origin}
    )

    assert response.status_code == 200


def test_trusted_origin_still_needs_the_token(client: TestClient) -> None:
    response = _signed_in(client).post("/api/test/write", headers={"Origin": FRONTEND})

    _assert_csrf_failed(response)


def test_rejection_is_readable_by_the_allowed_frontend(client: TestClient) -> None:
    """CORS headers wrap the 403 so the frontend can show the error."""
    response = _signed_in(client).post("/api/test/write", headers={"Origin": ALLOWED_ORIGIN})

    _assert_csrf_failed(response)
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN


def test_normalise_and_trusted_origins() -> None:
    assert normalise_origin("HTTPS://App.Example.com/") == "https://app.example.com"
    assert normalise_origin("null") is None
    assert normalise_origin("ftp://x.example") is None
    assert trusted_origins(["http://a.test"], "https://b.test/path") == frozenset(
        {"http://a.test", "https://b.test"}
    )


# ----------------------------------------------------------- GET /auth/csrf


def test_csrf_endpoint_sets_a_readable_cookie_and_returns_the_token(client: TestClient) -> None:
    response = client.get("/api/auth/csrf")

    assert response.status_code == 200
    token = response.json()["csrf_token"]
    assert len(token) >= 32
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{CSRF_COOKIE_NAME}={token};")
    assert "HttpOnly" not in cookie
    assert "SameSite=lax" in cookie
    assert "Path=/" in cookie
    assert "Domain" not in cookie
    assert "Secure" not in cookie
    assert client.cookies[CSRF_COOKIE_NAME] == token


def test_csrf_endpoint_keeps_an_existing_token(client: TestClient) -> None:
    first = client.get("/api/auth/csrf").json()["csrf_token"]

    assert client.get("/api/auth/csrf").json()["csrf_token"] == first


def test_csrf_endpoint_replaces_a_malformed_token(client: TestClient) -> None:
    client.cookies.set(CSRF_COOKIE_NAME, MALFORMED)

    token = client.get("/api/auth/csrf").json()["csrf_token"]

    assert token != MALFORMED
    assert len(token) >= 32


def test_csrf_token_from_the_endpoint_unlocks_writes(client: TestClient) -> None:
    token = client.get("/api/auth/csrf").json()["csrf_token"]
    client.cookies.set(SESSION_COOKIE_NAME, "session-value")

    assert client.post("/api/test/write", headers={"X-CSRF-Token": token}).status_code == 200


def test_csrf_cookie_is_secure_in_production(make_client: MakeClient) -> None:
    client = make_client(
        environment="production",
        frontend_url=FRONTEND,
        cors_origins=[FRONTEND],
        session_secret=SESSION_SECRET,
    )

    response = client.get("/api/auth/csrf")

    assert "Secure" in response.headers["set-cookie"]
