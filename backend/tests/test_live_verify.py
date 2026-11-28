"""Domain verification: only the well-known token file of the URL's host.

The fixture server is local, so fetches need settings that allow loopback
(local demo mode keeps the URL's scheme and port). Public hosts are always
fetched at https://<host>/.well-known/launchaudit-verification.txt, which
is checked with a mock transport and a stubbed resolver.
"""

import httpx
import pytest
from live_test_server import LiveTestServer, RouteResponse

from app.services.live import ssrf_client
from app.services.live.verify import (
    VERIFICATION_PATH,
    verification_host,
    verification_url,
    verify_domain,
)

TOKEN = "launchaudit-verify-7f3a9c2e"  # noqa: S105 - fake test value, not a secret


@pytest.fixture
def live_server():
    with LiveTestServer() as server:
        yield server


@pytest.fixture
def loopback_settings(settings_factory):
    return settings_factory(allow_loopback_live_checks=True)


def test_token_file_verifies(live_server, loopback_settings):
    live_server.routes[VERIFICATION_PATH] = RouteResponse(status=200, body=TOKEN)
    assert verify_domain(live_server.url, TOKEN, loopback_settings) is True


def test_token_file_with_surrounding_whitespace_verifies(live_server, loopback_settings):
    live_server.routes[VERIFICATION_PATH] = RouteResponse(status=200, body=f"\n  {TOKEN}\n")
    assert verify_domain(live_server.url, TOKEN, loopback_settings) is True


def test_wrong_token_in_file_does_not_verify(live_server, loopback_settings):
    live_server.routes[VERIFICATION_PATH] = RouteResponse(status=200, body="some-other-token")
    assert verify_domain(live_server.url, TOKEN, loopback_settings) is False


def test_meta_tag_no_longer_verifies(live_server, loopback_settings):
    live_server.routes["/"] = RouteResponse(
        status=200,
        body=f'<html><head><meta name="launchaudit-verification" content="{TOKEN}"></head></html>',
    )
    assert verify_domain(live_server.url, TOKEN, loopback_settings) is False


def test_user_path_and_query_are_ignored(live_server, loopback_settings):
    """A token served under the user's own path never counts; only the
    host-level well-known file is fetched."""
    seen: list[str] = []

    def record(handler):
        seen.append(handler.path)
        return RouteResponse(status=200, body=TOKEN)

    live_server.routes["/uploads/x/.well-known/launchaudit-verification.txt"] = record
    live_server.routes[VERIFICATION_PATH] = RouteResponse(status=404, body="nope")
    url = f"{live_server.url}/uploads/x?next=/.well-known/launchaudit-verification.txt"
    assert verify_domain(url, TOKEN, loopback_settings) is False
    assert seen == []


def test_redirect_from_token_file_is_not_followed(live_server, loopback_settings):
    live_server.routes[VERIFICATION_PATH] = RouteResponse(
        status=302, headers=[("Location", "/elsewhere.txt")]
    )
    live_server.routes["/elsewhere.txt"] = RouteResponse(status=200, body=TOKEN)
    assert verify_domain(live_server.url, TOKEN, loopback_settings) is False


def test_nothing_served_does_not_verify(live_server, loopback_settings):
    assert verify_domain(live_server.url, TOKEN, loopback_settings) is False


def test_unreachable_does_not_verify(loopback_settings):
    with LiveTestServer() as server:
        closed_url = server.url
    assert verify_domain(closed_url, TOKEN, loopback_settings) is False


def test_blocked_target_does_not_verify(live_server):
    # No settings passed: loopback stays blocked, so verification fails
    # instead of probing the local address.
    live_server.routes[VERIFICATION_PATH] = RouteResponse(status=200, body=TOKEN)
    assert verify_domain(live_server.url, TOKEN) is False


def test_empty_token_or_url_does_not_verify(live_server, loopback_settings):
    assert verify_domain(live_server.url, "", loopback_settings) is False
    assert verify_domain("", TOKEN, loopback_settings) is False


# ------------------------------------------------------- public hosts


@pytest.mark.parametrize(
    "url",
    [
        "https://Shop.Example.com/",
        "http://shop.example.com/checkout?x=1#frag",
        "https://shop.example.com:8443/app/",
        "https://user:pw@shop.example.com./",
    ],
)
def test_public_url_maps_to_https_host_well_known(url):
    assert verification_host(url) == "shop.example.com"
    assert verification_url(url) == (
        "https://shop.example.com/.well-known/launchaudit-verification.txt"
    )
    # allow_local changes nothing for a public host.
    assert verification_url(url, allow_local=True) == verification_url(url)


def test_public_host_is_fetched_only_at_https_well_known(monkeypatch):
    monkeypatch.setattr(ssrf_client, "resolve_host", lambda host, port: ["93.184.216.34"])
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        if request.url.path == VERIFICATION_PATH:
            return httpx.Response(200, text=TOKEN)
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    assert verify_domain("http://shop.example.com:8080/a/b?c=d", TOKEN, transport=transport)
    assert requested == ["https://shop.example.com/.well-known/launchaudit-verification.txt"]


def test_non_http_url_has_no_verification_url():
    assert verification_url("ftp://shop.example.com/") is None
    assert verification_host("not a url") is None
