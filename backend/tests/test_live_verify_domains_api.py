"""Server-issued domain tokens: issue, reuse, scope, check, and use by runs.

POST /api/domains/verification issues (or reuses) a token per owner and
host; runs verify with that stored token only, never with a token the
client sends.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.api.routers import domains as domains_router
from app.api.routers import runs as runs_router
from app.core.config import Settings
from app.core.ratelimit import reset as reset_rate_limits
from app.core.security import issue_session_token
from app.db import get_db
from app.main import create_app
from app.models import Base
from app.repositories.domain_verifications import DomainVerificationRepository
from app.services.live import ssrf_client, verify
from app.services.live.verify import (
    PENDING_TOKEN_TTL,
    check_domain_token,
    issue_domain_token,
    stored_domain_token,
)

SettingsFactory = Callable[..., Settings]

TEST_SESSION_SECRET = "test-session-secret-0123456789abcdef0123456789"  # noqa: S105
USER_A = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
USER_B = UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")
FILE_URL = "https://shop.example.com/.well-known/launchaudit-verification.txt"


def _bearer(user_id: UUID) -> dict[str, str]:
    token = issue_session_token(
        TEST_SESSION_SECRET,
        user_id=user_id,
        email=f"{user_id.hex[:6]}@example.com",
        name=None,
        picture_url=None,
        demo=False,
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def db_session(tmp_path: Path) -> Iterator[Session]:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'test.db'}", connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    maker = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with maker() as session:
        reset_rate_limits(session)
        yield session
    engine.dispose()


@pytest.fixture
def run_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_execute_run(run_id: UUID, settings: Settings, review_fn: object = None, **kw: Any):
        calls.append({"run_id": run_id, **kw})

    monkeypatch.setattr(runs_router, "execute_run", fake_execute_run)
    return calls


@pytest.fixture
def client(settings_factory: SettingsFactory, db_session: Session, tmp_path: Path) -> TestClient:
    settings = settings_factory(
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        artifact_dir=tmp_path / "artifacts",
        session_secret=TEST_SESSION_SECRET,
    )
    app = create_app(settings)
    app.include_router(domains_router.router, prefix="/api")
    app.dependency_overrides[get_db] = lambda: db_session
    return TestClient(app, raise_server_exceptions=False)


def _issue(client: TestClient, url: str, headers: dict[str, str] | None = None) -> Any:
    return client.post("/api/domains/verification", json={"url": url}, headers=headers or {})


# ----------------------------------------------------------------- issue


def test_issue_returns_host_token_and_well_known_url(client: TestClient) -> None:
    response = _issue(client, "https://Shop.Example.com:8443/checkout?x=1", _bearer(USER_A))
    assert response.status_code == 200
    body = response.json()
    assert body["host"] == "shop.example.com"
    assert body["file_url"] == FILE_URL
    assert body["token"].startswith("launchaudit-verify-")
    assert len(body["token"]) > 40
    assert body["verified"] is False
    expires = datetime.fromisoformat(body["expires_at"])
    assert timedelta(days=6) < expires - datetime.now(UTC) <= PENDING_TOKEN_TTL


def test_issue_reuses_token_per_owner_and_host(client: TestClient) -> None:
    first = _issue(client, "https://shop.example.com/", _bearer(USER_A)).json()
    again = _issue(client, "http://shop.example.com/other", _bearer(USER_A)).json()
    other_user = _issue(client, "https://shop.example.com/", _bearer(USER_B)).json()
    guest = _issue(client, "https://shop.example.com/").json()
    other_host = _issue(client, "https://api.example.com/", _bearer(USER_A)).json()

    assert again["token"] == first["token"]
    assert len({first["token"], other_user["token"], guest["token"], other_host["token"]}) == 4


def test_issue_rejects_bad_urls(client: TestClient) -> None:
    assert _issue(client, "ftp://shop.example.com/").status_code == 422
    assert _issue(client, "not a url").status_code == 422
    extra = client.post(
        "/api/domains/verification", json={"url": "https://a.example.com", "token": "mine"}
    )
    assert extra.status_code == 422


def test_expired_unverified_token_is_replaced(db_session: Session) -> None:
    then = datetime(2026, 1, 1, tzinfo=UTC)
    old = issue_domain_token(db_session, "https://shop.example.com", "u1", now=then)
    later = then + PENDING_TOKEN_TTL + timedelta(minutes=1)
    assert stored_domain_token(db_session, "https://shop.example.com", "u1", now=later) is None
    new = issue_domain_token(db_session, "https://shop.example.com", "u1", now=later)
    assert new.token != old.token
    assert stored_domain_token(db_session, "https://shop.example.com", "u1", now=later) == (
        new.token
    )


# ----------------------------------------------------------------- check


def _serve(monkeypatch: pytest.MonkeyPatch, body_for: Callable[[], str]) -> list[str]:
    """Route verification fetches to a mock that serves `body_for()`."""
    monkeypatch.setattr(ssrf_client, "resolve_host", lambda host, port: ["93.184.216.34"])
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == verify.VERIFICATION_PATH:
            return httpx.Response(200, text=body_for())
        return httpx.Response(404)

    real = verify.verify_domain

    def with_mock(url: str, token: str, settings: Any = None, **_: Any) -> bool:
        return real(url, token, settings, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(verify, "verify_domain", with_mock)
    return requested


def test_check_verifies_only_at_the_hosts_well_known_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    issued = _issue(client, "https://shop.example.com/app", _bearer(USER_A)).json()
    served = {"body": "unrelated"}
    requested = _serve(monkeypatch, lambda: served["body"])

    check = client.post(
        "/api/domains/verification/check",
        json={"url": "https://shop.example.com/app?q=1"},
        headers=_bearer(USER_A),
    )
    assert check.status_code == 200
    assert check.json()["verified"] is False

    served["body"] = issued["token"]
    check = client.post(
        "/api/domains/verification/check",
        json={"url": "https://shop.example.com/app?q=1"},
        headers=_bearer(USER_A),
    ).json()
    assert check == {
        "host": "shop.example.com",
        "file_url": FILE_URL,
        "verified": True,
        "verified_at": check["verified_at"],
    }
    assert check["verified_at"] is not None
    assert set(requested) == {FILE_URL}

    # Verified tokens no longer expire.
    ticket = _issue(client, "https://shop.example.com/", _bearer(USER_A)).json()
    assert ticket["verified"] is True
    assert ticket["expires_at"] is None
    assert ticket["token"] == issued["token"]


def test_another_users_served_token_does_not_verify_you(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    a_token = _issue(client, "https://shop.example.com/", _bearer(USER_A)).json()["token"]
    _issue(client, "https://shop.example.com/", _bearer(USER_B))
    _serve(monkeypatch, lambda: a_token)

    check = client.post(
        "/api/domains/verification/check",
        json={"url": "https://shop.example.com/"},
        headers=_bearer(USER_B),
    )
    assert check.json()["verified"] is False


def test_check_without_issued_token_is_unverified(client: TestClient) -> None:
    check = client.post(
        "/api/domains/verification/check", json={"url": "https://nothing.example.com/"}
    )
    assert check.status_code == 200
    assert check.json()["verified"] is False


def test_check_service_clears_verified_when_file_removed(
    db_session: Session, settings_factory: SettingsFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    ticket = issue_domain_token(db_session, "https://shop.example.com", "u1")
    served = {"body": ticket.token}
    _serve(monkeypatch, lambda: served["body"])
    settings = settings_factory()
    assert check_domain_token(db_session, settings, "https://shop.example.com", "u1").verified
    served["body"] = ""
    assert not check_domain_token(db_session, settings, "https://shop.example.com", "u1").verified
    record = DomainVerificationRepository(db_session).find("shop.example.com", "u1")
    assert record is not None
    assert record.verified_at is None


# ------------------------------------------------------------------ runs


def test_run_uses_server_token_not_client_token(
    client: TestClient, run_calls: list[dict[str, Any]]
) -> None:
    issued = _issue(client, "https://shop.example.com/", _bearer(USER_A)).json()

    created = client.post(
        "/api/runs",
        data={
            "project_name": "Shop",
            "repo_url": "https://github.com/example/shop",
            "live_url": "https://shop.example.com/store",
            "domain_token": "client-chosen-token",
        },
        headers=_bearer(USER_A),
    )
    assert created.status_code == 201
    assert run_calls[-1]["domain_token"] == issued["token"]

    # User B has no token for the host: their run gets none, even though
    # user A's token exists and B sends one.
    client.post(
        "/api/runs",
        data={
            "project_name": "Shop",
            "repo_url": "https://github.com/example/shop",
            "live_url": "https://shop.example.com/",
            "domain_token": issued["token"],
        },
        headers=_bearer(USER_B),
    )
    assert run_calls[-1]["domain_token"] is None


def test_rerun_uses_the_original_owners_token(
    client: TestClient, run_calls: list[dict[str, Any]]
) -> None:
    issued = _issue(client, "https://shop.example.com/", _bearer(USER_A)).json()
    original = client.post(
        "/api/runs",
        data={
            "project_name": "Shop",
            "repo_url": "https://github.com/example/shop",
            "live_url": "https://shop.example.com/",
        },
        headers=_bearer(USER_A),
    ).json()

    rerun = client.post(
        f"/api/runs/{original['id']}/rerun",
        json={"domain_token": "ignored"},
        headers=_bearer(USER_A),
    )
    assert rerun.status_code == 201
    assert run_calls[-1]["domain_token"] == issued["token"]


def test_guest_run_uses_guest_token_for_host(
    client: TestClient, run_calls: list[dict[str, Any]]
) -> None:
    guest = _issue(client, "https://shop.example.com/").json()
    client.post(
        "/api/runs",
        data={
            "project_name": "Shop",
            "repo_url": "https://github.com/example/shop",
            "live_url": "https://shop.example.com/",
        },
    )
    assert run_calls[-1]["domain_token"] == guest["token"]


# ------------------------------------------------------------- rate limits


@pytest.fixture
def make_limited_client(
    settings_factory: SettingsFactory, db_session: Session, tmp_path: Path
) -> Callable[..., TestClient]:
    def build(**overrides: Any) -> TestClient:
        settings = settings_factory(
            database_url=f"sqlite:///{tmp_path / 'test.db'}",
            artifact_dir=tmp_path / "artifacts",
            session_secret=TEST_SESSION_SECRET,
            trusted_proxy_hops=1,
            **overrides,
        )
        app = create_app(settings)
        app.dependency_overrides[get_db] = lambda: db_session
        return TestClient(app, raise_server_exceptions=False)

    return build


def _check(client: TestClient, headers: dict[str, str]) -> Any:
    return client.post(
        "/api/domains/verification/check",
        json={"url": "https://nothing.example.com/"},
        headers=headers,
    )


def _assert_rate_limited(response: Any) -> None:
    assert response.status_code == 429
    assert response.json() == {
        "error": {
            "code": "rate_limited",
            "message": "Too many domain verification requests. Try again later.",
        }
    }


def test_domain_rate_limits_default_to_thirty_per_hour(settings_factory: SettingsFactory) -> None:
    settings = settings_factory()
    assert settings.domain_token_rate_limit_per_hour == 30
    assert settings.domain_check_rate_limit_per_hour == 30


def test_token_issue_is_rate_limited_per_user(
    make_limited_client: Callable[..., TestClient],
) -> None:
    client = make_limited_client(domain_token_rate_limit_per_hour=2)
    ip = {"X-Forwarded-For": "203.0.113.7"}
    user_a = {**_bearer(USER_A), **ip}

    statuses = [_issue(client, "https://shop.example.com/", user_a).status_code for _ in range(2)]
    blocked = _issue(client, "https://shop.example.com/", user_a)

    assert statuses == [200, 200]
    _assert_rate_limited(blocked)
    # Keyed by user, not by the shared IP: another user and a guest still pass.
    assert _issue(client, "https://shop.example.com/", {**_bearer(USER_B), **ip}).status_code == 200
    assert _issue(client, "https://shop.example.com/", ip).status_code == 200


def test_check_is_rate_limited_per_guest_ip(
    make_limited_client: Callable[..., TestClient],
) -> None:
    client = make_limited_client(domain_check_rate_limit_per_hour=2)
    ip = {"X-Forwarded-For": "203.0.113.7"}

    statuses = [_check(client, ip).status_code for _ in range(2)]
    blocked = _check(client, ip)

    assert statuses == [200, 200]
    _assert_rate_limited(blocked)
    assert _check(client, {"X-Forwarded-For": "198.51.100.9"}).status_code == 200
    assert _check(client, {**_bearer(USER_A), **ip}).status_code == 200


def test_check_and_issue_have_separate_limits(
    make_limited_client: Callable[..., TestClient],
) -> None:
    client = make_limited_client(
        domain_token_rate_limit_per_hour=1, domain_check_rate_limit_per_hour=1
    )
    ip = {"X-Forwarded-For": "203.0.113.7"}

    assert _issue(client, "https://shop.example.com/", ip).status_code == 200
    _assert_rate_limited(_issue(client, "https://shop.example.com/", ip))
    assert _check(client, ip).status_code == 200
    _assert_rate_limited(_check(client, ip))


def test_invalid_payload_does_not_use_the_quota(
    make_limited_client: Callable[..., TestClient],
) -> None:
    client = make_limited_client(domain_token_rate_limit_per_hour=1)
    ip = {"X-Forwarded-For": "203.0.113.7"}

    assert _issue(client, "not a url", ip).status_code == 422
    assert _issue(client, "https://shop.example.com/", ip).status_code == 200
