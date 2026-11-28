"""Google sign-in, demo sign-in and session auth API tests.

Google is mocked: the code exchange goes through httpx.MockTransport and
the signing keys come from a fake JWKS client (a real PyJWKClient whose
fetch is replaced), so no test touches Google. ID tokens are real
RS256-signed JWTs. The app uses a SQLite test database via a get_db override.
"""

from __future__ import annotations

import base64
import hashlib
import io
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from jwt import PyJWKClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker

from app.api.deps import get_http_client, get_jwks_client
from app.api.routers import runs as runs_router
from app.core.config import Settings
from app.core.security import (
    CSRF_COOKIE_NAME,
    OAUTH_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    OAuthFlow,
    issue_oauth_flow_cookie,
    issue_session_token,
    verify_session_token,
)
from app.db import get_db
from app.main import create_app
from app.models import Base
from app.models.user import UserModel
from app.repositories.users import UserRepository
from app.services.auth.google import (
    EmailUnverifiedError,
    GoogleAuthError,
    GoogleProfile,
    verify_id_token,
)
from app.services.auth.users import upsert_google_user

SettingsFactory = Callable[..., Settings]
MakeClient = Callable[..., TestClient]

TEST_SESSION_SECRET = "test-session-secret-0123456789abcdef0123456789"  # noqa: S105
GOOGLE_CLIENT_ID = "test-client-id.apps.googleusercontent.com"
GOOGLE_CLIENT_SECRET = "test-google-client-secret"  # noqa: S105
GOOGLE_REDIRECT_URI = "http://localhost:8000/api/auth/google/callback"
GOOGLE_SUB = "google-sub-12345"
GOOGLE_EMAIL = "amina@example.com"
TEST_NONCE = "test-nonce-value"
PROD_FRONTEND = "https://app.example.com"
PRODUCTION: dict[str, Any] = {
    "environment": "production",
    "cors_origins": [PROD_FRONTEND],
    "frontend_url": PROD_FRONTEND,
    "google_redirect_uri": None,
}


def _b64url(value: int) -> str:
    size = (value.bit_length() + 7) // 8
    return base64.urlsafe_b64encode(value.to_bytes(size, "big")).rstrip(b"=").decode()


_PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _jwks() -> dict[str, Any]:
    numbers = _PRIVATE_KEY.public_key().public_numbers()
    return {
        "keys": [
            {
                "kty": "RSA",
                "kid": "test-key-1",
                "use": "sig",
                "alg": "RS256",
                "n": _b64url(numbers.n),
                "e": _b64url(numbers.e),
            }
        ]
    }


class FakeJwks(PyJWKClient):
    """PyJWKClient serving a fixed key set instead of fetching Google's."""

    def __init__(self, jwks: dict[str, Any] | None = None) -> None:
        super().__init__("https://jwks.invalid/certs", cache_jwk_set=False)
        self.jwks = _jwks() if jwks is None else jwks

    def fetch_data(self) -> Any:
        return self.jwks


def _private_pem(key) -> bytes:
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )


def _id_token(
    key=_PRIVATE_KEY, kid: str = "test-key-1", algorithm: str = "RS256", **overrides: Any
) -> str:
    claims: dict[str, Any] = {
        "iss": "https://accounts.google.com",
        "aud": GOOGLE_CLIENT_ID,
        "sub": GOOGLE_SUB,
        "email": GOOGLE_EMAIL,
        "email_verified": True,
        "name": "Amina Ahsan",
        "picture": "https://example.com/pic.jpg",
        "nonce": TEST_NONCE,
        "exp": int(time.time()) + 3600,
        "iat": int(time.time()),
    }
    claims.update(overrides)
    claims = {name: value for name, value in claims.items() if value is not None}
    signing_key = _private_pem(key) if algorithm == "RS256" else "x" * 32
    return jwt.encode(claims, signing_key, algorithm=algorithm, headers={"kid": kid})


class GoogleStub:
    """Answers the token endpoint with a fixed ID token and records the form."""

    def __init__(self, id_token: str | None = None, status: int = 200) -> None:
        self.id_token = id_token
        self.status = status
        self.forms: list[dict[str, list[str]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = urlparse(str(request.url)).path
        if path != "/token":
            raise AssertionError(f"unexpected Google request to {request.url!s}")
        self.forms.append(parse_qs(request.content.decode()))
        if self.status != 200:
            return httpx.Response(self.status, json={"error": "invalid_grant"})
        return httpx.Response(200, json={"id_token": self.id_token, "token_type": "Bearer"})


@pytest.fixture
def db_session(tmp_path: Path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with maker() as session:
        yield session
    engine.dispose()


@pytest.fixture
def make_auth_client(
    settings_factory: SettingsFactory, db_session: Session, tmp_path: Path
) -> MakeClient:
    """Build a client for an app with Google + sessions configured by default.

    Any settings override (e.g. `google_client_id=None`) changes the
    configuration. The client talks https so Secure cookies round-trip.
    """

    def build(**overrides: Any) -> TestClient:
        values: dict[str, Any] = {
            "google_client_id": GOOGLE_CLIENT_ID,
            "google_client_secret": GOOGLE_CLIENT_SECRET,
            "google_redirect_uri": GOOGLE_REDIRECT_URI,
            "session_secret": TEST_SESSION_SECRET,
            "artifact_dir": tmp_path / "artifacts",
        }
        values.update(overrides)
        app = create_app(settings_factory(**values))
        app.dependency_overrides[get_db] = lambda: db_session
        app.dependency_overrides[get_jwks_client] = FakeJwks
        _use_google(app, GoogleStub(_id_token()))
        return TestClient(app, base_url="https://testserver", raise_server_exceptions=False)

    return build


def _use_google(app: Any, stub: GoogleStub) -> GoogleStub:
    app.dependency_overrides[get_http_client] = lambda: httpx.Client(
        transport=httpx.MockTransport(stub)
    )
    return stub


@pytest.fixture
def auth_client(make_auth_client: MakeClient) -> TestClient:
    return make_auth_client()


def _login(client: TestClient) -> dict[str, str]:
    """Start Google sign-in; returns the query parameters sent to Google."""
    response = client.get("/api/auth/google/login", follow_redirects=False)
    assert response.status_code == 302
    query = parse_qs(urlparse(response.headers["location"]).query)
    return {name: values[0] for name, values in query.items()}


def _callback(
    client: TestClient,
    params: dict[str, str],
    *,
    state: str | None = None,
    stub: GoogleStub | None = None,
    **claims: Any,
) -> httpx.Response:
    """Return from Google with an ID token for this login's nonce."""
    if stub is None:
        stub = GoogleStub(_id_token(**{"nonce": params["nonce"], **claims}))
    _use_google(client.app, stub)
    return client.get(
        "/api/auth/google/callback",
        params={"code": "test-code", "state": params["state"] if state is None else state},
        follow_redirects=False,
    )


def _set_cookies(response: httpx.Response) -> dict[str, str]:
    """`Set-Cookie` headers by cookie name."""
    return {header.split("=", 1)[0]: header for header in response.headers.get_list("set-cookie")}


def _assert_sign_in_failed(response: httpx.Response, code: str = "google_failed") -> None:
    """A failed callback goes back to the sign-in page with an error code,
    sets no session, and always expires the single-use flow cookie."""
    assert response.status_code == 302
    assert response.headers["location"] == f"http://localhost:3000/sign-in?error={code}"
    cookies = _set_cookies(response)
    assert SESSION_COOKIE_NAME not in cookies
    assert CSRF_COOKIE_NAME not in cookies
    assert "Max-Age=0" in cookies[OAUTH_COOKIE_NAME]


def _zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("app.py", "print('hello')\n")
    return buffer.getvalue()


def _session_cookie(response: httpx.Response) -> str:
    return str(response.cookies[SESSION_COOKIE_NAME])


# ---------------------------------------------------------------- providers


def test_providers_google_and_demo_outside_production(auth_client: TestClient) -> None:
    response = auth_client.get("/api/auth/providers")

    assert response.status_code == 200
    assert response.json() == {"google": True, "demo": True}


def test_providers_demo_only_when_google_unconfigured(make_auth_client: MakeClient) -> None:
    client = make_auth_client(google_client_id=None)

    assert client.get("/api/auth/providers").json() == {"google": False, "demo": True}


def test_providers_none_without_session_secret(make_auth_client: MakeClient) -> None:
    client = make_auth_client(session_secret=None)

    assert client.get("/api/auth/providers").json() == {"google": False, "demo": False}


def test_providers_in_production_hide_demo_unless_enabled(make_auth_client: MakeClient) -> None:
    assert make_auth_client(**PRODUCTION).get("/api/auth/providers").json() == {
        "google": True,
        "demo": False,
    }
    enabled = make_auth_client(**PRODUCTION, demo_login_enabled=True)
    assert enabled.get("/api/auth/providers").json() == {"google": True, "demo": True}


def test_google_does_not_need_an_explicit_redirect_uri(make_auth_client: MakeClient) -> None:
    client = make_auth_client(google_redirect_uri=None)

    assert client.get("/api/auth/providers").json()["google"] is True
    assert _login(client)["redirect_uri"] == "http://localhost:3000/api/auth/google/callback"


# -------------------------------------------------------------- google login


def test_google_login_redirects_with_state_pkce_and_nonce(auth_client: TestClient) -> None:
    response = auth_client.get("/api/auth/google/login", follow_redirects=False)

    assert response.status_code == 302
    location = urlparse(response.headers["location"])
    assert location.netloc == "accounts.google.com"
    assert location.path == "/o/oauth2/v2/auth"
    query = {name: values[0] for name, values in parse_qs(location.query).items()}
    assert query["client_id"] == GOOGLE_CLIENT_ID
    assert query["redirect_uri"] == GOOGLE_REDIRECT_URI
    assert query["response_type"] == "code"
    assert query["scope"] == "openid email profile"
    assert query["code_challenge_method"] == "S256"
    assert len(query["code_challenge"]) == 43  # base64url(SHA-256) without padding
    assert len(query["state"]) >= 32
    assert len(query["nonce"]) >= 32
    # The PKCE verifier itself never leaves the server-signed cookie.
    assert "code_verifier" not in query


def test_google_login_sets_short_lived_httponly_flow_cookie(auth_client: TestClient) -> None:
    response = auth_client.get("/api/auth/google/login", follow_redirects=False)

    cookie = _set_cookies(response)[OAUTH_COOKIE_NAME]
    assert "HttpOnly" in cookie
    assert "Max-Age=600" in cookie
    assert "SameSite=lax" in cookie
    assert "Path=/api/auth/google" in cookie
    assert "Domain" not in cookie
    query = parse_qs(urlparse(response.headers["location"]).query)
    assert query["state"][0] not in cookie, "the flow cookie is signed, not the raw state"


def test_each_login_gets_fresh_state_and_nonce(auth_client: TestClient) -> None:
    first, second = _login(auth_client), _login(auth_client)

    assert first["state"] != second["state"]
    assert first["nonce"] != second["nonce"]
    assert first["code_challenge"] != second["code_challenge"]


def test_google_login_404_when_unconfigured(make_auth_client: MakeClient) -> None:
    client = make_auth_client(google_client_id=None)

    response = client.get("/api/auth/google/login", follow_redirects=False)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_google_login_404_without_session_secret(make_auth_client: MakeClient) -> None:
    client = make_auth_client(session_secret=None)

    assert client.get("/api/auth/google/login", follow_redirects=False).status_code == 404


# ------------------------------------------------------------ google callback


def test_callback_creates_user_and_sets_session_and_csrf_cookies(
    auth_client: TestClient, db_session: Session
) -> None:
    params = _login(auth_client)
    stub = GoogleStub(_id_token(nonce=params["nonce"]))

    response = _callback(auth_client, params, stub=stub)

    assert response.status_code == 302
    assert response.headers["location"] == "http://localhost:3000/auth/callback"
    assert "token" not in response.headers["location"]

    cookies = _set_cookies(response)
    assert "HttpOnly" in cookies[SESSION_COOKIE_NAME]
    assert "HttpOnly" not in cookies[CSRF_COOKIE_NAME]
    assert "Max-Age=0" in cookies[OAUTH_COOKIE_NAME]
    claims = verify_session_token(_session_cookie(response), TEST_SESSION_SECRET)
    assert claims is not None
    assert claims.email == GOOGLE_EMAIL
    assert claims.demo is False

    user = UserRepository(db_session).get_by_google_sub(GOOGLE_SUB)
    assert user is not None
    assert user.id == claims.user_id
    assert user.name == "Amina Ahsan"
    assert user.is_demo is False


def test_callback_sends_pkce_verifier_matching_the_challenge(auth_client: TestClient) -> None:
    params = _login(auth_client)
    stub = GoogleStub(_id_token(nonce=params["nonce"]))

    assert _callback(auth_client, params, stub=stub).status_code == 302

    form = stub.forms[0]
    verifier = form["code_verifier"][0]
    digest = hashlib.sha256(verifier.encode()).digest()
    assert base64.urlsafe_b64encode(digest).rstrip(b"=").decode() == params["code_challenge"]
    assert form["redirect_uri"] == [GOOGLE_REDIRECT_URI]
    assert form["grant_type"] == ["authorization_code"]


def test_callback_without_flow_cookie_is_state_mismatch(
    auth_client: TestClient, make_auth_client: MakeClient
) -> None:
    params = _login(auth_client)
    other_browser = make_auth_client()

    _assert_sign_in_failed(_callback(other_browser, params), "state_mismatch")


def test_callback_with_wrong_state_is_state_mismatch(auth_client: TestClient) -> None:
    params = _login(auth_client)

    _assert_sign_in_failed(_callback(auth_client, params, state="forged"), "state_mismatch")


def test_callback_with_state_from_another_login_is_state_mismatch(
    auth_client: TestClient,
) -> None:
    stale = _login(auth_client)
    _login(auth_client)  # the cookie now belongs to the newer login

    _assert_sign_in_failed(_callback(auth_client, stale), "state_mismatch")


def test_callback_with_forged_flow_cookie_is_state_mismatch(
    auth_client: TestClient, make_auth_client: MakeClient
) -> None:
    params = _login(auth_client)
    forged = issue_oauth_flow_cookie(
        "attacker-secret-0123456789abcdef0123456789",
        OAuthFlow(state=params["state"], code_verifier="v" * 43, nonce=params["nonce"]),
    )
    attacker = make_auth_client()
    attacker.cookies.set(OAUTH_COOKIE_NAME, forged)

    _assert_sign_in_failed(_callback(attacker, params), "state_mismatch")


def test_callback_with_genuine_flow_cookie_in_a_fresh_jar_succeeds(
    auth_client: TestClient, make_auth_client: MakeClient
) -> None:
    """Control for the forged-cookie test: setting the cookie by hand works
    when it is the one we signed."""
    params = _login(auth_client)
    genuine = auth_client.cookies[OAUTH_COOKIE_NAME]
    other = make_auth_client()
    other.cookies.set(OAUTH_COOKIE_NAME, genuine)

    assert _callback(other, params).headers["location"].endswith("/auth/callback")


def test_flow_cookie_is_single_use(auth_client: TestClient) -> None:
    params = _login(auth_client)
    assert _callback(auth_client, params).headers["location"].endswith("/auth/callback")

    _assert_sign_in_failed(_callback(auth_client, params), "state_mismatch")


def test_callback_missing_code_is_google_failed(auth_client: TestClient) -> None:
    params = _login(auth_client)

    response = auth_client.get(
        "/api/auth/google/callback", params={"state": params["state"]}, follow_redirects=False
    )

    _assert_sign_in_failed(response)


def test_callback_google_error_param_is_google_failed(auth_client: TestClient) -> None:
    params = _login(auth_client)

    response = auth_client.get(
        "/api/auth/google/callback",
        params={"error": "access_denied", "state": params["state"]},
        follow_redirects=False,
    )

    _assert_sign_in_failed(response)


def test_callback_exchange_failure_is_google_failed(auth_client: TestClient) -> None:
    params = _login(auth_client)

    response = _callback(auth_client, params, stub=GoogleStub(status=400))

    _assert_sign_in_failed(response)
    assert "invalid_grant" not in response.text


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "another-app"},
        {"iss": "https://evil.example.com"},
        {"exp": int(time.time()) - 10},
        {"nonce": "a-different-nonce"},
        {"nonce": None},
        {"sub": None},
        {"kid": "rotated-away-key"},
        {"key": _OTHER_KEY},
        {"algorithm": "HS256"},
    ],
    ids=["aud", "iss", "exp", "nonce", "no-nonce", "no-sub", "kid", "signature", "alg"],
)
def test_callback_rejects_bad_id_tokens(auth_client: TestClient, claims: dict[str, Any]) -> None:
    params = _login(auth_client)
    token_claims = {"nonce": params["nonce"], **claims}

    response = _callback(auth_client, params, stub=GoogleStub(_id_token(**token_claims)))

    _assert_sign_in_failed(response)


def test_callback_unverified_email_is_email_unverified(auth_client: TestClient) -> None:
    params = _login(auth_client)

    _assert_sign_in_failed(_callback(auth_client, params, email_verified=False), "email_unverified")


def test_callback_production_cookies(make_auth_client: MakeClient) -> None:
    client = make_auth_client(**PRODUCTION)
    params = _login(client)
    assert params["redirect_uri"] == f"{PROD_FRONTEND}/api/auth/google/callback"

    response = _callback(client, params)

    assert response.headers["location"] == f"{PROD_FRONTEND}/auth/callback"
    cookies = _set_cookies(response)
    session_cookie = cookies[SESSION_COOKIE_NAME]
    for part in ("HttpOnly", "Secure", "SameSite=lax", "Path=/"):
        assert part in session_cookie
    assert "Domain" not in session_cookie
    assert "Secure" in cookies[CSRF_COOKIE_NAME]
    assert "HttpOnly" not in cookies[CSRF_COOKIE_NAME]


def test_callback_twice_updates_profile_without_duplicating(
    auth_client: TestClient, db_session: Session
) -> None:
    assert _callback(auth_client, _login(auth_client)).status_code == 302

    response = _callback(auth_client, _login(auth_client), name="Amina Renamed", picture=None)

    assert response.headers["location"].endswith("/auth/callback")
    rows = db_session.scalars(select(UserModel)).all()
    assert len(rows) == 1
    assert UserRepository(db_session).get_by_google_sub(GOOGLE_SUB).name == "Amina Renamed"


def test_concurrent_upserts_for_a_new_user_create_one_row(tmp_path: Path) -> None:
    """Two sign-ins for the same new Google account racing each other must
    both succeed and leave exactly one user row behind."""
    engine = create_engine(
        f"sqlite:///{tmp_path / 'race.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    profile = GoogleProfile(sub="race-sub", email="race@example.com", name="Race", picture=None)
    barrier = threading.Barrier(2)
    results: list[Any] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            barrier.wait(timeout=10)
            with maker() as session:
                user = upsert_google_user(session, profile)
                session.commit()
                results.append(user.id)
        except BaseException as exc:  # collected and asserted below
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=15)

    assert errors == []
    assert len(results) == 2
    assert results[0] == results[1]
    with maker() as session:
        rows = session.scalars(select(UserModel)).all()
        assert len(rows) == 1
    engine.dispose()


# ------------------------------------------------------ ID token verification


def _verify(token: str, nonce: str = TEST_NONCE) -> GoogleProfile:
    return verify_id_token(FakeJwks(), token, client_id=GOOGLE_CLIENT_ID, nonce=nonce)


def test_verify_id_token_accepts_a_valid_token() -> None:
    profile = _verify(_id_token())

    assert profile == GoogleProfile(
        sub=GOOGLE_SUB,
        email=GOOGLE_EMAIL,
        name="Amina Ahsan",
        picture="https://example.com/pic.jpg",
    )


def test_verify_id_token_accepts_the_bare_google_issuer() -> None:
    assert _verify(_id_token(iss="accounts.google.com")).sub == GOOGLE_SUB


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "another-app"},
        {"iss": "https://accounts.google.com.evil.example"},
        {"exp": int(time.time()) - 10},
        {"nonce": "other"},
        {"nonce": None},
        {"iat": None},
    ],
    ids=["aud", "iss", "exp", "nonce", "no-nonce", "no-iat"],
)
def test_verify_id_token_rejects(claims: dict[str, Any]) -> None:
    with pytest.raises(GoogleAuthError) as excinfo:
        _verify(_id_token(**claims))
    assert excinfo.value.reason == "google_failed"


@pytest.mark.parametrize("value", [False, "false", None])
def test_verify_id_token_requires_verified_email(value: Any) -> None:
    with pytest.raises(EmailUnverifiedError) as excinfo:
        _verify(_id_token(email_verified=value))
    assert excinfo.value.reason == "email_unverified"


def test_verify_id_token_rejects_garbage() -> None:
    with pytest.raises(GoogleAuthError):
        _verify("not-a-jwt")


# --------------------------------------------------------------- demo login


def test_demo_login_creates_a_fresh_demo_user_each_time(
    make_auth_client: MakeClient, db_session: Session
) -> None:
    client = make_auth_client(google_client_id=None)

    first = client.post("/api/auth/demo-login")
    client.cookies.clear()
    second = client.post("/api/auth/demo-login")

    assert first.status_code == 200
    assert second.status_code == 200
    one, two = first.json(), second.json()
    assert one["user"]["id"] != two["user"]["id"]
    assert one["user"]["email"] != two["user"]["email"]
    for body in (one, two):
        assert "token" not in body, "the session token must not be in the body"
        assert body["demo"] is True
        assert body["user"]["name"] == "Demo user"
        assert body["user"]["demo"] is True
        assert body["user"]["email"].startswith("demo-")
        assert body["user"]["email"].endswith("@demo.launchaudit.local")
    assert len(db_session.scalars(select(UserModel)).all()) == 2


def test_demo_login_sets_session_and_csrf_cookies(make_auth_client: MakeClient) -> None:
    client = make_auth_client(google_client_id=None)

    response = client.post("/api/auth/demo-login")

    cookies = _set_cookies(response)
    assert "HttpOnly" in cookies[SESSION_COOKIE_NAME]
    assert "SameSite=lax" in cookies[SESSION_COOKIE_NAME]
    assert "Secure" not in cookies[SESSION_COOKIE_NAME]
    assert "HttpOnly" not in cookies[CSRF_COOKIE_NAME]
    claims = verify_session_token(_session_cookie(response), TEST_SESSION_SECRET)
    assert claims is not None
    assert claims.demo is True
    assert str(claims.user_id) == response.json()["user"]["id"]


def test_demo_login_available_alongside_google_outside_production(
    auth_client: TestClient,
) -> None:
    assert auth_client.post("/api/auth/demo-login").status_code == 200


def test_demo_login_disabled_in_production_by_default(make_auth_client: MakeClient) -> None:
    response = make_auth_client(**PRODUCTION).post("/api/auth/demo-login")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_demo_login_enabled_in_production_by_flag(make_auth_client: MakeClient) -> None:
    client = make_auth_client(**PRODUCTION, demo_login_enabled=True)

    response = client.post("/api/auth/demo-login")

    assert response.status_code == 200
    assert "Secure" in _set_cookies(response)[SESSION_COOKIE_NAME]


def test_demo_login_disabled_without_session_secret(make_auth_client: MakeClient) -> None:
    client = make_auth_client(google_client_id=None, session_secret=None)

    assert client.post("/api/auth/demo-login").status_code == 404


def test_demo_login_while_signed_in_needs_csrf_token(make_auth_client: MakeClient) -> None:
    client = make_auth_client()
    client.post("/api/auth/demo-login")

    blocked = client.post("/api/auth/demo-login")
    allowed = client.post(
        "/api/auth/demo-login", headers={"X-CSRF-Token": client.cookies[CSRF_COOKIE_NAME]}
    )

    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "csrf_failed"
    assert allowed.status_code == 200


# ------------------------------------------------- demo login: CSRF and limits


def test_demo_login_from_a_cross_site_origin_is_rejected(
    make_auth_client: MakeClient, db_session: Session
) -> None:
    """Login CSRF: a cross-site form POST has no session cookie, but must
    not sign the victim's browser in to an attacker-made account."""
    client = make_auth_client()

    response = client.post("/api/auth/demo-login", headers={"Origin": "https://evil.example"})

    assert response.status_code == 403
    assert response.json() == {
        "error": {"code": "csrf_failed", "message": "Cross-site request blocked."}
    }
    assert SESSION_COOKIE_NAME not in _set_cookies(response)
    assert db_session.scalars(select(UserModel)).all() == []


@pytest.mark.parametrize(
    "origin",
    [
        "http://localhost:3000",  # FRONTEND_URL: browser requests via the Next proxy
        "https://testserver",  # the API's own origin
        None,  # API clients and server-side callers send no Origin
    ],
)
def test_demo_login_from_a_trusted_or_absent_origin_is_allowed(
    make_auth_client: MakeClient, origin: str | None
) -> None:
    client = make_auth_client()
    headers = {"Origin": origin} if origin is not None else {}

    response = client.post("/api/auth/demo-login", headers=headers)

    assert response.status_code == 200
    assert SESSION_COOKIE_NAME in _set_cookies(response)


def test_demo_login_rate_limit_defaults_to_five_per_hour(settings_factory: SettingsFactory) -> None:
    assert settings_factory().demo_login_rate_limit_per_hour == 5


def test_demo_login_is_rate_limited_per_client_ip(
    make_auth_client: MakeClient, db_session: Session
) -> None:
    client = make_auth_client(demo_login_rate_limit_per_hour=2, trusted_proxy_hops=1)
    first_ip = {"X-Forwarded-For": "203.0.113.7"}

    allowed = []
    for _ in range(2):
        client.cookies.clear()
        allowed.append(client.post("/api/auth/demo-login", headers=first_ip).status_code)
    client.cookies.clear()
    blocked = client.post("/api/auth/demo-login", headers=first_ip)
    client.cookies.clear()
    other_ip = client.post("/api/auth/demo-login", headers={"X-Forwarded-For": "198.51.100.9"})

    assert allowed == [200, 200]
    assert blocked.status_code == 429
    assert blocked.json() == {
        "error": {"code": "rate_limited", "message": "Too many demo sign-ins. Try again later."}
    }
    assert SESSION_COOKIE_NAME not in _set_cookies(blocked)
    assert other_ip.status_code == 200
    assert len(db_session.scalars(select(UserModel)).all()) == 3


def test_demo_login_unavailable_is_404_not_rate_limited(make_auth_client: MakeClient) -> None:
    client = make_auth_client(**PRODUCTION, demo_login_rate_limit_per_hour=1)

    statuses = [client.post("/api/auth/demo-login").status_code for _ in range(3)]

    assert statuses == [404, 404, 404]


def test_demo_user_audits_also_count_against_the_client_ip(
    make_auth_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Signing in again as a fresh demo user does not reset the audit quota."""
    monkeypatch.setattr(runs_router, "execute_run", lambda *args, **kwargs: None)
    client = make_auth_client(audit_rate_limit_per_hour=2, trusted_proxy_hops=1)
    ip = {"X-Forwarded-For": "203.0.113.7"}

    def demo_audit() -> int:
        client.cookies.clear()
        assert client.post("/api/auth/demo-login", headers=ip).status_code == 200
        csrf = {"X-CSRF-Token": client.cookies[CSRF_COOKIE_NAME], **ip}
        return _create_run(client, headers=csrf).status_code

    statuses = [demo_audit() for _ in range(3)]
    client.cookies.clear()
    guest_same_ip = _create_run(client, headers=ip)
    guest_other_ip = _create_run(client, headers={"X-Forwarded-For": "198.51.100.9"})

    assert statuses == [201, 201, 429]
    assert guest_same_ip.status_code == 429
    assert guest_other_ip.status_code == 201


def test_google_user_audits_are_not_limited_by_the_client_ip(
    make_auth_client: MakeClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only demo users share the IP quota; real accounts keep their own."""
    monkeypatch.setattr(runs_router, "execute_run", lambda *args, **kwargs: None)
    client = make_auth_client(audit_rate_limit_per_hour=1, trusted_proxy_hops=1)
    ip = {"X-Forwarded-For": "203.0.113.7"}
    assert _create_run(client, headers=ip).status_code == 201  # guest uses the IP quota
    token = issue_session_token(
        TEST_SESSION_SECRET,
        user_id=UUID("cccccccc-cccc-4ccc-8ccc-cccccccccccc"),
        email=GOOGLE_EMAIL,
        name=None,
        picture_url=None,
        demo=False,
    )

    response = _create_run(client, headers={"Authorization": f"Bearer {token}", **ip})

    assert response.status_code == 201


# -------------------------------------------------------------------- /me


def _demo_sign_in(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/auth/demo-login")
    assert response.status_code == 200
    return response.json()["user"]


def test_me_after_demo_login_uses_the_cookie_and_the_user_id(auth_client: TestClient) -> None:
    user = _demo_sign_in(auth_client)

    response = auth_client.get("/api/auth/me")

    assert response.status_code == 200
    body = response.json()
    assert body["subject"] == user["id"], "the principal subject is the user id"
    assert body["email"] == user["email"]
    assert body["name"] == "Demo user"
    assert body["demo"] is True


def test_me_with_bearer_session_token(auth_client: TestClient) -> None:
    user_id = UUID(int=7)
    token = issue_session_token(
        TEST_SESSION_SECRET,
        user_id=user_id,
        email="amina@example.com",
        name="Amina",
        picture_url=None,
        demo=False,
    )

    response = auth_client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json()["subject"] == str(user_id)


def test_me_with_bad_session_cookie_is_401(auth_client: TestClient) -> None:
    auth_client.cookies.set(SESSION_COOKIE_NAME, "not-a-session")

    assert auth_client.get("/api/auth/me").status_code == 401


def test_me_with_expired_session_is_401(auth_client: TestClient) -> None:
    token = issue_session_token(
        TEST_SESSION_SECRET,
        user_id=UUID(int=1),
        email="amina@example.com",
        name=None,
        picture_url=None,
        demo=False,
        expires_in_days=-1,
    )
    auth_client.cookies.set(SESSION_COOKIE_NAME, token)

    assert auth_client.get("/api/auth/me").status_code == 401


def test_me_anonymous_is_401(auth_client: TestClient) -> None:
    response = auth_client.get("/api/auth/me")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


def test_flow_cookie_is_not_a_session(auth_client: TestClient) -> None:
    flow_cookie = issue_oauth_flow_cookie(
        TEST_SESSION_SECRET, OAuthFlow(state="s" * 43, code_verifier="v" * 43, nonce="n" * 43)
    )
    auth_client.cookies.set(SESSION_COOKIE_NAME, flow_cookie)

    assert auth_client.get("/api/auth/me").status_code == 401


def test_session_cookie_works_in_production(make_auth_client: MakeClient) -> None:
    client = make_auth_client(**PRODUCTION, demo_login_enabled=True)
    user = _demo_sign_in(client)

    response = client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["subject"] == user["id"]


# ------------------------------------------------------------------ logout


def test_logout_clears_session_and_csrf_cookies(auth_client: TestClient) -> None:
    _demo_sign_in(auth_client)

    response = auth_client.post(
        "/api/auth/logout", headers={"X-CSRF-Token": auth_client.cookies[CSRF_COOKIE_NAME]}
    )

    assert response.status_code == 200
    assert response.json() == {"signed_out": True}
    cookies = _set_cookies(response)
    assert "Max-Age=0" in cookies[SESSION_COOKIE_NAME]
    assert "Max-Age=0" in cookies[CSRF_COOKIE_NAME]
    assert "Path=/" in cookies[SESSION_COOKIE_NAME]
    assert auth_client.get("/api/auth/me").status_code == 401


def test_logout_with_session_but_no_csrf_token_is_403(auth_client: TestClient) -> None:
    _demo_sign_in(auth_client)

    response = auth_client.post("/api/auth/logout")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_failed"
    assert auth_client.get("/api/auth/me").status_code == 200


def test_logout_production_cookies_are_secure(make_auth_client: MakeClient) -> None:
    response = make_auth_client(**PRODUCTION).post("/api/auth/logout")

    cookies = _set_cookies(response)
    assert "Secure" in cookies[SESSION_COOKIE_NAME]
    assert "Secure" in cookies[CSRF_COOKIE_NAME]


# ----------------------------------------------------------- runs linkage


def _create_run(client: TestClient, **kwargs: Any) -> httpx.Response:
    return client.post(
        "/api/runs",
        data={"project_name": "Demo shop"},
        files={"zip_file": ("app.zip", _zip_bytes(), "application/zip")},
        **kwargs,
    )


def test_run_created_with_session_cookie_is_owned_not_guest(
    auth_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _demo_sign_in(auth_client)
    monkeypatch.setattr(runs_router, "execute_run", lambda *args, **kwargs: None)

    response = _create_run(
        auth_client, headers={"X-CSRF-Token": auth_client.cookies[CSRF_COOKIE_NAME]}
    )

    assert response.status_code == 201
    assert response.json()["is_guest"] is False


def test_run_created_with_session_cookie_without_csrf_is_403(
    auth_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _demo_sign_in(auth_client)
    monkeypatch.setattr(runs_router, "execute_run", lambda *args, **kwargs: None)

    response = _create_run(auth_client)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_failed"


def test_run_created_without_cookie_is_guest(
    auth_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runs_router, "execute_run", lambda *args, **kwargs: None)

    response = _create_run(auth_client)

    assert response.status_code == 201
    assert response.json()["is_guest"] is True
