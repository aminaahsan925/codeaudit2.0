"""Rate-limit keys behind reverse proxies.

Guests are keyed by the X-Forwarded-For entry `trusted_proxy_hops` from the
right; client-controlled leftmost entries never change the bucket. Signed-in
callers are keyed by user id regardless of IP.
"""

from collections.abc import Callable
from uuid import uuid4

import pytest
from starlette.requests import Request

from app.core.config import Settings
from app.core.ratelimit import client_ip, rate_limit_key
from app.core.security import SESSION_COOKIE_NAME, Principal, issue_session_token

PEER = "10.0.0.7"
SESSION_SECRET = "test-session-secret-for-client-ip-tests"  # noqa: S105 - test value


def _request(*forwarded_for: str, peer: str | None = PEER, cookie: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded_for]
    if cookie is not None:
        headers.append((b"cookie", cookie.encode()))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/runs",
        "headers": headers,
        "client": (peer, 52000) if peer is not None else None,
    }
    return Request(scope)


def _guest_key(settings: Settings, request: Request) -> str:
    return rate_limit_key(request, settings, None, None)


@pytest.mark.parametrize(
    ("header", "hops", "expected"),
    [
        ("203.0.113.5", 1, "203.0.113.5"),
        ("198.51.100.9, 203.0.113.5", 1, "203.0.113.5"),
        ("203.0.113.5, 76.76.21.1", 2, "203.0.113.5"),
        ("1.1.1.1, 203.0.113.5, 76.76.21.1", 2, "203.0.113.5"),
        ("2001:db8::1, 76.76.21.1", 2, "2001:db8::1"),
    ],
)
def test_picks_entry_hops_from_the_right(header: str, hops: int, expected: str) -> None:
    assert client_ip(_request(header), hops) == expected


def test_repeated_headers_are_joined_in_order() -> None:
    request = _request("1.1.1.1, 203.0.113.5", "76.76.21.1")
    assert client_ip(request, 2) == "203.0.113.5"


@pytest.mark.parametrize("hops", [1, 2])
def test_spoofed_leftmost_entries_do_not_change_bucket(
    settings_factory: Callable[..., Settings], hops: int
) -> None:
    settings = settings_factory(trusted_proxy_hops=hops)
    trusted = ["203.0.113.5", "76.76.21.1"][-hops:]
    honest = _request(", ".join(trusted))
    keys = {_guest_key(settings, honest)}
    for spoof in ("6.6.6.6", "8.8.8.8, 9.9.9.9", "not-an-ip"):
        keys.add(_guest_key(settings, _request(", ".join([spoof, *trusted]))))
    assert keys == {"ip:203.0.113.5" if hops == 2 else "ip:76.76.21.1"}


def test_missing_header_falls_back_to_peer(settings_factory: Callable[..., Settings]) -> None:
    settings = settings_factory(trusted_proxy_hops=1)
    assert _guest_key(settings, _request()) == f"ip:{PEER}"


def test_too_few_entries_falls_back_to_peer() -> None:
    assert client_ip(_request("203.0.113.5"), 2) == PEER


def test_zero_hops_ignores_header() -> None:
    assert client_ip(_request("203.0.113.5"), 0) == PEER


def test_invalid_entry_falls_back_to_peer() -> None:
    assert client_ip(_request("203.0.113.5, garbage"), 1) == PEER


def test_no_peer_and_no_header_is_unknown() -> None:
    assert client_ip(_request(peer=None), 1) == "unknown"


def test_principal_user_is_keyed_by_id(settings_factory: Callable[..., Settings]) -> None:
    settings = settings_factory(trusted_proxy_hops=1)
    user_id = uuid4()
    principal = Principal(subject="someone@example.com", user_id=user_id)
    for header in ("203.0.113.5", "6.6.6.6, 198.51.100.9"):
        key = rate_limit_key(_request(header), settings, principal, None)
        assert key == f"user:{user_id}"


def test_cookie_session_user_is_keyed_by_id(settings_factory: Callable[..., Settings]) -> None:
    settings = settings_factory(trusted_proxy_hops=1, session_secret=SESSION_SECRET)
    user_id = uuid4()
    token = issue_session_token(
        SESSION_SECRET,
        user_id=user_id,
        email="someone@example.com",
        name=None,
        picture_url=None,
        demo=False,
    )
    request = _request("203.0.113.5", cookie=f"{SESSION_COOKIE_NAME}={token}")
    assert _guest_key(settings, request) == f"user:{user_id}"
