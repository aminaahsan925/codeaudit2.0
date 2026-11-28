"""Session token, cookie and OAuth flow tests: issue, verify, expiry, tampering, attributes."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
import pytest
from starlette.responses import Response

from app.core.security import (
    CSRF_COOKIE_NAME,
    OAUTH_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    SESSION_ISSUER,
    OAuthFlow,
    clear_csrf_cookie,
    clear_oauth_cookie,
    clear_session_cookie,
    constant_time_equals,
    is_well_formed_csrf_token,
    issue_oauth_flow_cookie,
    issue_session_token,
    new_csrf_token,
    read_oauth_flow_cookie,
    set_csrf_cookie,
    set_oauth_cookie,
    set_session_cookie,
    verify_session_token,
)

# Fixed values for tests only; long enough to satisfy the minimum secret length.
SECRET = "test-session-secret-0123456789abcdef0123456789"  # noqa: S105
OTHER_SECRET = "other-session-secret-0123456789abcdef0123456789"  # noqa: S105


@pytest.fixture
def user_id():
    return uuid4()


def test_session_round_trip(user_id) -> None:
    token = issue_session_token(
        SECRET,
        user_id=user_id,
        email="amina@example.com",
        name="Amina",
        picture_url="https://example.com/pic.jpg",
        demo=False,
    )

    claims = verify_session_token(token, SECRET)

    assert claims is not None
    assert claims.user_id == user_id
    assert claims.email == "amina@example.com"
    assert claims.name == "Amina"
    assert claims.picture_url == "https://example.com/pic.jpg"
    assert claims.demo is False


def test_session_demo_flag_survives(user_id) -> None:
    token = issue_session_token(
        SECRET,
        user_id=user_id,
        email="demo@launchaudit.local",
        name="Demo User",
        picture_url=None,
        demo=True,
    )

    claims = verify_session_token(token, SECRET)

    assert claims is not None
    assert claims.demo is True
    assert claims.name == "Demo User"
    assert claims.picture_url is None


def test_session_expired_token_is_rejected(user_id) -> None:
    token = issue_session_token(
        SECRET,
        user_id=user_id,
        email="amina@example.com",
        name=None,
        picture_url=None,
        demo=False,
        expires_in_days=-1,
    )

    assert verify_session_token(token, SECRET) is None


def test_session_wrong_secret_is_rejected(user_id) -> None:
    token = issue_session_token(
        SECRET,
        user_id=user_id,
        email="amina@example.com",
        name=None,
        picture_url=None,
        demo=False,
    )

    assert verify_session_token(token, OTHER_SECRET) is None


def test_session_tampered_token_is_rejected(user_id) -> None:
    token = issue_session_token(
        SECRET,
        user_id=user_id,
        email="amina@example.com",
        name=None,
        picture_url=None,
        demo=False,
    )
    tampered = token[:-2] + ("aa" if token[-2:] != "aa" else "bb")

    assert verify_session_token(tampered, SECRET) is None


@pytest.mark.parametrize("bad_token", ["", "not-a-token", "a.b", "a.b.c.d"])
def test_session_malformed_token_is_rejected(bad_token: str) -> None:
    assert verify_session_token(bad_token, SECRET) is None


def test_session_token_without_expiry_is_rejected(user_id) -> None:
    token = jwt.encode(
        {"iss": SESSION_ISSUER, "sub": str(user_id), "email": "a@example.com"},
        SECRET,
        algorithm="HS256",
    )

    assert verify_session_token(token, SECRET) is None


def test_session_token_with_wrong_issuer_is_rejected(user_id) -> None:
    now = datetime.now(UTC)
    token = jwt.encode(
        {
            "iss": "someone-else",
            "sub": str(user_id),
            "email": "a@example.com",
            "iat": now,
            "exp": now + timedelta(days=1),
        },
        SECRET,
        algorithm="HS256",
    )

    assert verify_session_token(token, SECRET) is None


FLOW = OAuthFlow(state="state-" + "s" * 40, code_verifier="v" * 86, nonce="nonce-" + "n" * 40)


def _token(user_id) -> str:
    return issue_session_token(
        SECRET,
        user_id=user_id,
        email="amina@example.com",
        name=None,
        picture_url=None,
        demo=False,
    )


def _cookie_header(set_cookie) -> str:
    response = Response()
    set_cookie(response)
    return response.headers["set-cookie"]


# ------------------------------------------------------------- OAuth flow


def test_oauth_flow_cookie_round_trip() -> None:
    value = issue_oauth_flow_cookie(SECRET, FLOW)

    assert read_oauth_flow_cookie(value, SECRET) == FLOW
    for secret_part in (FLOW.state, FLOW.code_verifier, FLOW.nonce):
        assert secret_part not in value.split(".")[2]


def test_oauth_flow_cookie_wrong_secret_is_rejected() -> None:
    assert read_oauth_flow_cookie(issue_oauth_flow_cookie(SECRET, FLOW), OTHER_SECRET) is None


def test_oauth_flow_cookie_expired_is_rejected() -> None:
    value = issue_oauth_flow_cookie(SECRET, FLOW, expires_in_minutes=-1)

    assert read_oauth_flow_cookie(value, SECRET) is None


@pytest.mark.parametrize("value", [None, "", "not-a-cookie", "a.b.c"])
def test_oauth_flow_cookie_malformed_is_rejected(value) -> None:
    assert read_oauth_flow_cookie(value, SECRET) is None


def test_oauth_flow_cookie_missing_fields_is_rejected() -> None:
    now = datetime.now(UTC)
    value = jwt.encode(
        {
            "iss": SESSION_ISSUER,
            "purpose": "oauth-flow",
            "state": "s",
            "iat": now,
            "exp": now + timedelta(minutes=5),
        },
        SECRET,
        algorithm="HS256",
    )

    assert read_oauth_flow_cookie(value, SECRET) is None


def test_session_token_is_not_an_oauth_flow(user_id) -> None:
    assert read_oauth_flow_cookie(_token(user_id), SECRET) is None


def test_oauth_flow_is_not_a_session_token() -> None:
    assert verify_session_token(issue_oauth_flow_cookie(SECRET, FLOW), SECRET) is None


# ---------------------------------------------------------------- cookies


def test_session_cookie_outside_production(user_id) -> None:
    token = _token(user_id)
    cookie = _cookie_header(lambda r: set_session_cookie(r, token, production=False))

    assert f"{SESSION_COOKIE_NAME}={token}" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=lax" in cookie
    assert "Secure" not in cookie
    assert "Max-Age=2592000" in cookie
    assert "Path=/" in cookie
    assert "Domain" not in cookie


def test_session_cookie_in_production_is_secure_lax_host_only(user_id) -> None:
    cookie = _cookie_header(lambda r: set_session_cookie(r, _token(user_id), production=True))

    assert "HttpOnly" in cookie
    assert "Secure" in cookie
    assert "SameSite=lax" in cookie
    assert "SameSite=none" not in cookie
    assert "Path=/" in cookie
    assert "Domain" not in cookie


@pytest.mark.parametrize("production", [False, True])
def test_csrf_cookie_is_readable_lax_and_secure_only_in_production(production: bool) -> None:
    token = new_csrf_token()
    cookie = _cookie_header(lambda r: set_csrf_cookie(r, token, production=production))

    assert cookie.startswith(f"{CSRF_COOKIE_NAME}={token};")
    assert "HttpOnly" not in cookie
    assert "SameSite=lax" in cookie
    assert "Path=/" in cookie
    assert "Domain" not in cookie
    assert ("Secure" in cookie) is production


@pytest.mark.parametrize("production", [False, True])
def test_oauth_cookie_is_short_lived_httponly_and_path_scoped(production: bool) -> None:
    cookie = _cookie_header(lambda r: set_oauth_cookie(r, "value", production=production))

    assert cookie.startswith(f"{OAUTH_COOKIE_NAME}=value;")
    assert "HttpOnly" in cookie
    assert "Max-Age=600" in cookie
    assert "SameSite=lax" in cookie
    assert "Path=/api/auth/google" in cookie
    assert ("Secure" in cookie) is production


@pytest.mark.parametrize("production", [False, True])
def test_clear_cookies_expire_them_with_matching_attributes(production: bool) -> None:
    session = _cookie_header(lambda r: clear_session_cookie(r, production=production))
    csrf = _cookie_header(lambda r: clear_csrf_cookie(r, production=production))
    oauth = _cookie_header(lambda r: clear_oauth_cookie(r, production=production))

    for cookie, name in ((session, SESSION_COOKIE_NAME), (csrf, CSRF_COOKIE_NAME)):
        assert cookie.startswith(f"{name}=")
        assert "Max-Age=0" in cookie
        assert "Path=/" in cookie
        assert ("Secure" in cookie) is production
    assert "HttpOnly" in session
    assert "HttpOnly" not in csrf
    assert "Max-Age=0" in oauth
    assert "Path=/api/auth/google" in oauth


def test_csrf_tokens_are_random_and_well_formed() -> None:
    first, second = new_csrf_token(), new_csrf_token()

    assert first != second
    assert is_well_formed_csrf_token(first)
    assert not is_well_formed_csrf_token(None)
    assert not is_well_formed_csrf_token("short")
    assert not is_well_formed_csrf_token("x" * 40 + ";")
    assert not is_well_formed_csrf_token("x" * 200)


def test_constant_time_equals() -> None:
    assert constant_time_equals("abc", "abc")
    assert not constant_time_equals("abc", "abd")
    assert not constant_time_equals("", "")
    assert not constant_time_equals(None, "abc")
    assert not constant_time_equals("abc", None)
