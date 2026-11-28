"""DNS pinning in the SSRF-safe client: resolve once, validate, connect to
the validated address. No test touches the network: the resolver is
stubbed and the socket layer is a fake httpcore backend (or the local
fixture server)."""

from __future__ import annotations

import ipaddress
import socket
from typing import Any

import httpcore
import pytest
from live_test_server import LiveTestServer, RouteResponse

from app.services.live import ssrf_client
from app.services.live.ssrf_client import SsrfBlockedError, SsrfSafeClient, assert_url_allowed


class FakeStream(httpcore.NetworkStream):
    """Answers every request with a fixed HTTP/1.1 response."""

    def __init__(self, log: dict[str, Any], response: bytes) -> None:
        self._log = log
        self._response = response
        self._sent = False

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._log.setdefault("written", b"")
        self._log["written"] += buffer

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if self._sent:
            return b""
        self._sent = True
        return self._response

    def close(self) -> None:
        pass

    def start_tls(
        self, ssl_context: Any, server_hostname: str | None = None, timeout: float | None = None
    ) -> httpcore.NetworkStream:
        self._log["sni"] = server_hostname
        return self

    def get_extra_info(self, info: str) -> Any:
        return None


class FakeBackend(httpcore.NetworkBackend):
    def __init__(self, response: bytes = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok") -> None:
        self.connects: list[tuple[str, int]] = []
        self.log: dict[str, Any] = {}
        self._response = response

    def connect_tcp(self, host: str, port: int, *args: Any, **kwargs: Any) -> FakeStream:
        self.connects.append((host, port))
        return FakeStream(self.log, self._response)


def _no_system_dns(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail on any hostname lookup; numeric addresses (which the socket
    layer passes through getaddrinfo without DNS) are still allowed."""
    real = socket.getaddrinfo

    def numeric_only(host: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            ipaddress.ip_address(host)
        except ValueError as exc:
            raise AssertionError(f"system DNS used for {host!r} at connect time") from exc
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", numeric_only)


def test_rebinding_resolver_cannot_redirect_the_connection(monkeypatch):
    """First answer public, every later answer internal: the client must
    resolve once and connect to the address it validated."""
    answers = iter([["93.184.216.34"]])
    calls: list[str] = []

    def rebinding_resolver(host: str, port: int) -> list[str]:
        calls.append(host)
        return next(answers, ["127.0.0.1"])

    monkeypatch.setattr(ssrf_client, "resolve_host", rebinding_resolver)
    _no_system_dns(monkeypatch)
    backend = FakeBackend()

    with SsrfSafeClient(network_backend=backend) as client:
        response = client.get("http://rebind.example/")

    assert response.status_code == 200
    assert calls == ["rebind.example"]
    assert backend.connects == [("93.184.216.34", 80)]
    assert b"Host: rebind.example\r\n" in backend.log["written"]


def test_https_keeps_hostname_for_sni_and_host_header(monkeypatch):
    monkeypatch.setattr(ssrf_client, "resolve_host", lambda host, port: ["93.184.216.34"])
    _no_system_dns(monkeypatch)
    backend = FakeBackend()

    with SsrfSafeClient(network_backend=backend) as client:
        response = client.get("https://Shop.Example.com/path")

    assert response.status_code == 200
    assert backend.connects == [("93.184.216.34", 443)]
    assert backend.log["sni"] == "shop.example.com"
    assert b"Host: shop.example.com\r\n" in backend.log["written"]
    # The response (and so any evidence built from it) keeps the hostname.
    assert response.request.url.host == "shop.example.com"


def test_redirect_is_resolved_validated_and_pinned_again(monkeypatch):
    resolved = {"start.example": ["93.184.216.34"], "next.example": ["10.0.0.7"]}
    monkeypatch.setattr(ssrf_client, "resolve_host", lambda host, port: resolved[host])
    _no_system_dns(monkeypatch)
    backend = FakeBackend(
        b"HTTP/1.1 302 Found\r\nLocation: http://next.example/\r\nContent-Length: 0\r\n\r\n"
    )

    with SsrfSafeClient(network_backend=backend) as client, pytest.raises(SsrfBlockedError):
        client.get("http://start.example/")
    # Only the validated first hop was ever connected.
    assert backend.connects == [("93.184.216.34", 80)]


def test_unpinned_host_is_refused_by_backend():
    backend = ssrf_client._PinnedBackend({}, FakeBackend())
    with pytest.raises(httpcore.ConnectError):
        backend.connect_tcp("never-validated.example", 80)
    with pytest.raises(httpcore.ConnectError):
        backend.connect_unix_socket("/var/run/docker.sock")


def test_pinned_connection_reaches_the_validated_address(monkeypatch):
    """End to end on a real socket: a made-up hostname pinned to the local
    fixture server (loopback allowed, demo mode) is served, with the
    original Host header."""
    seen: dict[str, str] = {}

    def route(handler: Any) -> RouteResponse:
        seen["host"] = handler.headers.get("Host", "")
        return RouteResponse(status=200, body="pinned")

    monkeypatch.setattr(ssrf_client, "resolve_host", lambda host, port: ["127.0.0.1"])
    with LiveTestServer() as server:
        server.routes["/"] = route
        port = server.url.rsplit(":", 1)[1].rstrip("/")
        _no_system_dns(monkeypatch)
        with SsrfSafeClient(allow_loopback=True) as client:
            response = client.get(f"http://app.pinned.test:{port}/")

    assert response.text == "pinned"
    assert seen["host"] == f"app.pinned.test:{port}"


@pytest.mark.parametrize(
    "address",
    [
        "100.64.0.1",  # CGNAT shared address space
        "100.127.255.254",
        "192.0.2.10",  # documentation
        "198.18.0.1",  # benchmarking
        "240.0.0.1",  # reserved
        "255.255.255.255",
        "224.0.0.1",  # multicast
        "64:ff9b::7f00:1",  # NAT64 of 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 of 169.254.169.254
        "2002:7f00:1::",  # 6to4 of 127.0.0.1
        "::ffff:10.0.0.1",
        "fc00::1",
        "fe80::1",
    ],
)
def test_non_global_answers_are_blocked(monkeypatch, address):
    monkeypatch.setattr(ssrf_client, "resolve_host", lambda host, port: [address])
    with pytest.raises(SsrfBlockedError):
        assert_url_allowed("http://looks-public.example/", allow_loopback=False)


@pytest.mark.parametrize("address", ["100.64.0.1", "64:ff9b::a9fe:a9fe", "255.255.255.255"])
def test_cgnat_nat64_metadata_and_broadcast_blocked_even_in_demo_mode(monkeypatch, address):
    monkeypatch.setattr(ssrf_client, "resolve_host", lambda host, port: [address])
    with pytest.raises(SsrfBlockedError):
        assert_url_allowed("http://looks-public.example/", allow_loopback=True)


def test_validated_addresses_are_returned(monkeypatch):
    monkeypatch.setattr(
        ssrf_client, "resolve_host", lambda host, port: ["93.184.216.34", "2606:2800:220:1::"]
    )
    assert assert_url_allowed("https://example.com/", allow_loopback=False) == [
        "93.184.216.34",
        "2606:2800:220:1::",
    ]
